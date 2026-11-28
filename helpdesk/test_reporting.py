"""Проверки расчётов на выборках с заранее известными результатами."""
from datetime import timedelta
from io import BytesIO

from django.core.exceptions import ValidationError
from django.utils import timezone
from openpyxl import load_workbook

from helpdesk.models import Ticket
from helpdesk.services import reporting
from helpdesk.services.report_export import export_workbook
from helpdesk.services.tickets import create_ticket
from helpdesk.tests import BaseCase


class ReportingTests(BaseCase):
    def make_ticket(self, **changes):
        ticket = create_ticket(self.author, "Не печатает принтер", "Кабинет 312")
        Ticket.objects.filter(pk=ticket.pk).update(**changes)
        ticket.refresh_from_db()
        return ticket

    def test_distribution_and_empty_values(self):
        empty = reporting.distribution([None])
        self.assertIsNone(empty["mean"])
        self.assertEqual(empty["count"], 0)
        result = reporting.distribution([30, None, 0, 20, 10])
        self.assertEqual(result["count"], 4)
        self.assertEqual(result["mean"], 15)
        self.assertEqual(result["median"], 15)
        self.assertAlmostEqual(result["p90"], 27)
        self.assertAlmostEqual(result["p95"], 28.5)
        self.assertAlmostEqual(result["deviation"], 125 ** 0.5)
        self.assertEqual(reporting.distribution([0])["mean"], 0)
        self.assertIsNone(reporting.percentage(1, 0))

    def test_invalid_periods_return_400_from_both_entry_points(self):
        self.client.force_login(self.vip)
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.get(username="manager"))
        for value in ("abc", "0", "-1", "367", "3.5"):
            for path in ("/dashboard/", "/dashboard/export/"):
                with self.subTest(value=value, path=path):
                    self.assertEqual(self.client.get(path, {"days": value}).status_code, 400)
        self.assertEqual(reporting.report_period("366")[0], 366)
        with self.assertRaises(ValidationError):
            reporting.report_period("bad")

    def test_lifetime_and_cycle_are_distinct_and_sla_includes_equality(self):
        now = timezone.now()
        start = now - timedelta(hours=1)
        ticket = self.make_ticket(
            created_at=now - timedelta(days=3), sla_started_at=start,
            first_response_at=start + timedelta(minutes=10),
            reaction_deadline=start + timedelta(minutes=10),
            resolved_at=start + timedelta(minutes=30),
            sla_deadline=start + timedelta(minutes=30), status=Ticket.Status.RESOLVED,
        )
        metrics = reporting.ticket_summary([ticket], now)
        self.assertEqual(metrics["response"]["mean"], 10)
        self.assertEqual(metrics["cycle"]["mean"], 30)
        self.assertEqual(metrics["lifetime"]["mean"], 3 * 24 * 60 - 30)
        self.assertEqual(metrics["reaction_sla"]["compliance_pct"], 100)
        self.assertEqual(metrics["resolution_sla"]["compliance_pct"], 100)

    def test_period_boundaries_queue_and_events_for_old_tickets(self):
        now = timezone.now()
        since = now - timedelta(days=7)
        old = self.make_ticket(
            created_at=since - timedelta(days=2), sla_started_at=since - timedelta(days=2),
            status=Ticket.Status.RESOLVED, resolved_at=now - timedelta(hours=1),
        )
        current = self.make_ticket(created_at=since, sla_started_at=since)
        self.make_ticket(created_at=now, sla_started_at=now)
        report = reporting.build_report(7, now)
        self.assertEqual([ticket.pk for ticket in report["tickets"]], [current.pk])
        self.assertEqual(report["queue"]["total"], 1)
        self.assertEqual(sum(row["created"] for row in report["daily"]), 1)
        self.assertEqual(sum(row["resolved"] for row in report["daily"]), 1)
        self.assertEqual(sum(row["metrics"]["total"] for row in report["groups"]), 1)
        self.assertEqual(report["comparison"][0]["previous"], 1)
        self.assertNotIn(old.pk, [ticket.pk for ticket in report["tickets"]])

    def test_sla_missing_invalid_late_and_pending(self):
        now = timezone.now()
        start = now - timedelta(hours=2)
        missing = self.make_ticket(sla_started_at=start, sla_deadline=None)
        invalid = self.make_ticket(sla_started_at=start, sla_deadline=start - timedelta(minutes=1))
        overdue = self.make_ticket(sla_started_at=start, sla_deadline=now - timedelta(minutes=1))
        late = self.make_ticket(sla_started_at=start, sla_deadline=start + timedelta(minutes=30),
                                resolved_at=start + timedelta(minutes=40), status=Ticket.Status.RESOLVED)
        result = reporting.sla_summary([missing, invalid, overdue, late], "sla_deadline", "resolved_at", now)
        self.assertEqual(result["without_deadline"], 1)
        self.assertEqual(result["invalid_deadline"], 1)
        self.assertEqual(result["overdue_now"], 1)
        self.assertEqual(result["late"], 1)
        self.assertEqual(result["compliance_pct"], 0)
        self.assertEqual(result["late_minutes"]["mean"], 10)

    def test_forecast_and_quality_checks(self):
        now = timezone.now()
        ticket = self.make_ticket(sla_started_at=now - timedelta(minutes=1),
                                 sla_deadline=now + timedelta(minutes=60), rating=4)
        forecast = reporting.deadline_forecast([ticket], now)
        self.assertEqual(forecast["within_hour"], 1)
        self.assertEqual(forecast["urgent_pct"], 100)
        counts = {row["code"]: row["count"] for row in reporting.quality_summary([ticket])}
        self.assertEqual(counts["rating_on_open_ticket"], 1)
        ticket.first_response_at = now
        ticket.resolved_at = now - timedelta(minutes=1)
        counts = {row["code"]: row["count"] for row in reporting.quality_summary([ticket])}
        self.assertEqual(counts["response_after_resolution"], 1)

    def test_export_retains_zero_and_user_text_is_not_formula(self):
        now = timezone.now()
        ticket = self.make_ticket(
            title='=HYPERLINK("https://example.org","x")',
            created_at=now - timedelta(minutes=1), sla_started_at=now - timedelta(minutes=1),
            resolved_at=now - timedelta(minutes=1), status=Ticket.Status.RESOLVED,
        )
        workbook = load_workbook(BytesIO(export_workbook(reporting.build_report(7, now))))
        self.assertEqual(workbook["Заявки"]["B2"].value, ticket.title)
        self.assertEqual(workbook["Заявки"]["B2"].data_type, "s")
        self.assertEqual(workbook["Заявки"]["M2"].value, 0)
        for name in ("SLA", "Группы", "Категории", "Динамика", "Очередь", "Качество данных", "Правила расчёта"):
            self.assertIn(name, workbook.sheetnames)

    def test_empty_export_has_headings_and_no_false_zero_average(self):
        report = reporting.build_report()
        self.assertEqual(report["metrics"]["total"], 0)
        self.assertIsNone(report["metrics"]["avg_minutes"])
        workbook = load_workbook(BytesIO(export_workbook(report)))
        self.assertEqual(workbook["Заявки"].max_row, 1)
        values = {row[0]: row[1] for row in workbook["Сводка"].iter_rows(min_row=2, values_only=True)}
        self.assertIsNone(values["Среднее время решения, мин"])
