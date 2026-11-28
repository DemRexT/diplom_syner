"""Регрессионные проверки прав на файлы, SLA и конкурентного назначения."""
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from helpdesk.forms import StatusForm, TicketForm
from helpdesk.models import Profile, Ticket
from helpdesk.services import tickets as svc
from helpdesk.tests import BaseCase
from helpdesk.uploads import validate_attachments

User = get_user_model()


class TicketSafetyTests(BaseCase):
    def ticket(self, files=()):
        return svc.create_ticket(self.author, "Не печатает принтер", "Кабинет 312", attachments=files)

    def test_attachment_permissions_and_legacy_media_url(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            ticket = self.ticket([SimpleUploadedFile("описание.txt", b"printer")])
            attachment = ticket.attachments.get()
            url = reverse("attachment_download", args=[attachment.pk])
            self.assertEqual(self.client.get(url).status_code, 302)
            self.client.force_login(self.vip)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.client.force_login(self.author)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), b"printer")
            self.assertIn("attachment;", response["Content-Disposition"])
            self.assertEqual(response["Cache-Control"], "private, no-store")
            self.assertEqual(self.client.get("/media/" + attachment.file.name).status_code, 404)
            self.client.force_login(ticket.assignee)
            self.assertEqual(self.client.get(url).status_code, 200)
            attachment.file.delete(save=False)
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_rejected_upload_is_visible_in_form_and_creates_nothing(self):
        self.client.force_login(self.author)
        response = self.client.post("/tickets/new/", {
            "title": "Принтер", "description": "Не печатает",
            "files": SimpleUploadedFile("script.html", b"<script>alert(1)</script>"),
        })
        self.assertContains(response, "Разрешены PDF")
        self.assertFalse(Ticket.objects.exists())
        with self.assertRaises(ValidationError):
            self.ticket([SimpleUploadedFile("fake.pdf", b"executable")])
        self.assertFalse(Ticket.objects.exists())

    def test_upload_limits_apply_to_service_and_form(self):
        with override_settings(ATTACHMENT_MAX_BYTES=3):
            with self.assertRaises(ValidationError):
                self.ticket([SimpleUploadedFile("file.txt", b"four")])
        with override_settings(ATTACHMENT_TOTAL_BYTES=5):
            with self.assertRaises(ValidationError):
                self.ticket([SimpleUploadedFile("a.txt", b"123"), SimpleUploadedFile("b.txt", b"456")])
        with self.assertRaises(ValidationError):
            validate_attachments([SimpleUploadedFile(f"{i}.txt", b"x") for i in range(6)])
        self.assertFalse(Ticket.objects.exists())
        form = TicketForm({"title": "Принтер", "description": "Ошибка"})
        self.assertTrue(form.is_valid())

    def test_transition_matrix_rejects_forged_post_and_stale_instance(self):
        ticket = self.ticket()
        stale = Ticket.objects.get(pk=ticket.pk)
        form = StatusForm({"status": Ticket.Status.NEW}, ticket=ticket)
        self.assertFalse(form.is_valid())
        self.client.force_login(ticket.assignee)
        self.client.post(reverse("ticket_detail", args=[ticket.pk]), {
            "action": "status", "status": Ticket.Status.NEW,
        })
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.Status.ASSIGNED)
        svc.change_status(ticket, Ticket.Status.RESOLVED, actor=ticket.assignee)
        svc.change_status(ticket, Ticket.Status.CLOSED, actor=self.author)
        with self.assertRaises(ValidationError):
            svc.change_status(stale, Ticket.Status.NEW, actor=ticket.assignee)
        with self.assertRaises(ValidationError):
            svc.reassign(ticket, ticket.assignee, ticket.assignee)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.Status.CLOSED)

    def test_reopen_resets_sla_and_rating_and_restarts_warning(self):
        ticket = self.ticket()
        svc.change_status(ticket, Ticket.Status.RESOLVED, actor=ticket.assignee)
        svc.rate(ticket, 4, self.author)
        Ticket.objects.filter(pk=ticket.pk).update(
            sla_warned=True, escalated=True, reaction_warned=True, reaction_escalated=True,
        )
        now = timezone.now() + timedelta(days=5)
        with patch("helpdesk.services.tickets.timezone.now", return_value=now):
            svc.reopen(ticket, self.author, "По-прежнему не печатает")
        ticket.refresh_from_db()
        self.assertEqual(ticket.sla_started_at, now)
        self.assertEqual(ticket.sla_deadline, now + timedelta(minutes=ticket.priority.sla.resolve_minutes))
        self.assertEqual(ticket.reaction_deadline, now + timedelta(minutes=ticket.priority.sla.reaction_minutes))
        self.assertIsNone(ticket.first_response_at)
        self.assertIsNone(ticket.rating)
        self.assertFalse(ticket.sla_warned or ticket.escalated or ticket.reaction_warned or ticket.reaction_escalated)
        self.assertEqual(ticket.sla_state(now), "ok")
        self.assertEqual(ticket.sla_used_percent(now), 0)
        stats = svc.check_sla(now=now + (ticket.sla_deadline - now) * 0.8)
        self.assertEqual(stats["warned"], 1)
        with self.assertRaises(ValidationError):
            svc.reopen(ticket, self.author)

    def test_first_reaction_warns_escalates_once_and_stops_after_response(self):
        ticket = self.ticket()
        start, deadline = ticket.sla_started_at, ticket.reaction_deadline
        soon = start + (deadline - start) * 0.8
        with patch("helpdesk.services.notify.notify") as notify, self.captureOnCommitCallbacks(execute=True):
            first = svc.check_sla(now=soon)
            self.assertEqual(first["reaction_warned"], 1)
        self.assertTrue(notify.called)
        self.assertEqual(svc.check_sla(now=soon)["reaction_warned"], 0)
        self.assertEqual(svc.check_sla(now=deadline)["reaction_escalated"], 1)
        self.assertEqual(svc.check_sla(now=deadline)["reaction_escalated"], 0)
        svc.add_comment(ticket, ticket.assignee, "Проверяю подключение")
        self.assertEqual(svc.check_sla(now=deadline + timedelta(hours=1))["reaction_escalated"], 0)

    def test_no_first_reaction_alert_after_answer_or_resolution(self):
        ticket = self.ticket()
        svc.add_comment(ticket, ticket.assignee, "Принято")
        stats = svc.check_sla(now=ticket.reaction_deadline + timedelta(seconds=1))
        self.assertEqual(stats["reaction_warned"] + stats["reaction_escalated"], 0)
        svc.change_status(ticket, Ticket.Status.RESOLVED, actor=ticket.assignee)
        self.assertEqual(svc.check_sla(now=ticket.reaction_deadline)["reaction_escalated"], 0)

    def test_unassigned_reaction_warning_goes_to_manager(self):
        ticket = self.ticket()
        Ticket.objects.filter(pk=ticket.pk).update(assignee=None)
        with patch("helpdesk.services.notify.notify") as notify, self.captureOnCommitCallbacks(execute=True):
            svc.check_sla(now=ticket.sla_started_at + (ticket.reaction_deadline - ticket.sla_started_at) * 0.8)
        recipients = [call.args[0] for call in notify.call_args_list]
        self.assertTrue(any(user.profile.role == Profile.Role.MANAGER for user in recipients))

    def test_invalid_rating_from_bot_returns_message(self):
        self.author.profile.vk_id = "1001"
        self.author.profile.save()
        ticket = self.ticket()
        from helpdesk.bots import core
        response = core.handle("vk", "1001", "", {"cmd": "rate", "id": ticket.pk, "v": "oops"})
        self.assertIn("Оценить можно", response[0].text)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.rating)


@skipUnless(connection.vendor == "postgresql", "Проверка конкурентных транзакций PostgreSQL")
class ConcurrentAssignmentTests(TransactionTestCase):
    def setUp(self):
        from django.core.management import call_command
        call_command("seed_demo", tickets=0, verbosity=0)

    def test_simultaneous_tickets_are_distributed(self):
        author_id = User.objects.get(username="petrova").pk
        barrier = Barrier(2)

        def create():
            close_old_connections()
            try:
                author = User.objects.get(pk=author_id)
                barrier.wait(timeout=10)
                with patch("helpdesk.services.tickets._notify_created"):
                    ticket = svc.create_ticket(author, "Сломалась мышь", "Нужна замена")
                return ticket.assignee_id
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: create(), range(2)))
        self.assertEqual(len(set(results)), 2)
