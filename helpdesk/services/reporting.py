"""Расчёты показателей поддержки по времени, SLA, группам и очереди."""
from collections import Counter, defaultdict
from datetime import timedelta
from math import ceil, floor, sqrt

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from helpdesk.models import KBArticle, Ticket


def report_period(value, now=None):
    try:
        days = int(value or 30)
    except (TypeError, ValueError):
        raise ValidationError("Период должен быть целым числом от 1 до 366.")
    if not 1 <= days <= 366:
        raise ValidationError("Период должен быть от 1 до 366 дней.")
    end = now or timezone.now()
    start = end - timedelta(days=days)
    return days, start, end


def percentage(part, total):
    if not total:
        return None
    return round(100 * part / total, 2)


def minutes_between(start, end):
    if start is None or end is None:
        return None
    minutes = (end - start).total_seconds() / 60
    if minutes < 0:
        return None
    return minutes


def percentile(values, share):
    if not values:
        return None
    position = (len(values) - 1) * share
    lower = floor(position)
    upper = ceil(position)
    weight = position - lower
    return values[lower] * (1 - weight) + values[upper] * weight


def distribution(samples):
    values = sorted(value for value in samples if value is not None)
    count = len(values)
    if not count:
        return dict(count=0, total=0, mean=None, minimum=None, maximum=None,
                    median=None, p90=None, p95=None, deviation=None, variation_pct=None)
    total = sum(values)
    mean = total / count
    variance = sum((value - mean) ** 2 for value in values) / count
    deviation = sqrt(variance)
    variation = 100 * deviation / mean if mean else None
    return {
        "count": count, "total": total, "mean": mean,
        "minimum": values[0], "maximum": values[-1],
        "median": percentile(values, 0.5),
        "p90": percentile(values, 0.9), "p95": percentile(values, 0.95),
        "deviation": deviation, "variation_pct": variation,
    }


def sla_summary(tickets, deadline_field, completion_field, now):
    result = Counter()
    lateness = []
    for ticket in tickets:
        deadline = getattr(ticket, deadline_field)
        completion = getattr(ticket, completion_field)
        start = ticket.sla_started_at or ticket.created_at
        if deadline is None:
            result["without_deadline"] += 1
            continue
        if deadline < start:
            result["invalid_deadline"] += 1
            continue
        if completion is not None:
            elapsed = minutes_between(start, completion)
            if elapsed is None:
                result["invalid_completion"] += 1
                continue
            result["completed"] += 1
            if completion <= deadline:
                result["on_time"] += 1
            else:
                result["late"] += 1
                lateness.append((completion - deadline).total_seconds() / 60)
        elif ticket.is_open:
            result["pending"] += 1
            if now >= deadline:
                result["overdue_now"] += 1
            else:
                result["within_deadline"] += 1
        else:
            result["finished_without_completion"] += 1
    result["compliance_pct"] = percentage(result["on_time"], result["completed"])
    result["late_minutes"] = distribution(lateness)
    return dict(result)


def ticket_summary(tickets, now):
    tickets = list(tickets)
    statuses = Counter(ticket.status for ticket in tickets)
    ratings = [ticket.rating for ticket in tickets if ticket.rating is not None]
    ratings_valid = [rating for rating in ratings if 1 <= rating <= 5]
    cycle_times = []
    lifetime_times = []
    response_times = []
    closed_times = []
    for ticket in tickets:
        start = ticket.sla_started_at or ticket.created_at
        cycle_times.append(minutes_between(start, ticket.resolved_at))
        lifetime_times.append(minutes_between(ticket.created_at, ticket.resolved_at))
        response_times.append(minutes_between(start, ticket.first_response_at))
        closed_times.append(minutes_between(ticket.resolved_at, ticket.closed_at))
    total = len(tickets)
    opened = sum(statuses[status] for status in Ticket.OPEN_STATUSES)
    solved = statuses[Ticket.Status.RESOLVED] + statuses[Ticket.Status.CLOSED]
    rated = len(ratings_valid)
    rating_counts = Counter(ratings_valid)
    response = distribution(response_times)
    cycle = distribution(cycle_times)
    lifetime = distribution(lifetime_times)
    closing = distribution(closed_times)
    reaction_sla = sla_summary(tickets, "reaction_deadline", "first_response_at", now)
    resolution_sla = sla_summary(tickets, "sla_deadline", "resolved_at", now)
    return {
        "total": total, "open": opened, "solved": solved,
        "closed": statuses[Ticket.Status.CLOSED],
        "unassigned": sum(ticket.is_open and ticket.assignee_id is None for ticket in tickets),
        "solved_pct": percentage(solved, total),
        "rated": rated, "rating_coverage_pct": percentage(rated, solved),
        "rating": sum(ratings_valid) / rated if rated else None,
        "rating_counts": {value: rating_counts[value] for value in range(1, 6)},
        "response": response, "cycle": cycle, "lifetime": lifetime, "closing": closing,
        "reaction_sla": reaction_sla, "resolution_sla": resolution_sla,
        "statuses": dict(statuses),
        "authors": len({ticket.author_id for ticket in tickets}),
    }


def grouped_summary(tickets, key, label, now):
    buckets = defaultdict(list)
    labels = {}
    total = len(tickets)
    for ticket in tickets:
        identifier = key(ticket)
        buckets[identifier].append(ticket)
        labels[identifier] = label(ticket)
    rows = []
    for identifier, items in buckets.items():
        metrics = ticket_summary(items, now)
        rows.append({
            "id": identifier, "name": labels[identifier],
            "share_pct": percentage(len(items), total),
            "metrics": metrics,
        })
    rows.sort(key=lambda row: (-row["metrics"]["total"], row["name"], str(row["id"])))
    return rows


def daily_activity(tickets, start, end):
    created = Counter()
    resolved = Counter()
    closed = Counter()
    for ticket in tickets:
        for field, counts in (
            ("created_at", created), ("resolved_at", resolved), ("closed_at", closed)):
            moment = getattr(ticket, field)
            if moment is not None and start <= moment < end:
                day = timezone.localtime(moment).date()
                counts[day] += 1
    day = timezone.localtime(start).date()
    last_day = timezone.localtime(end).date()
    if timezone.localtime(end).time().isoformat() == "00:00:00":
        last_day -= timedelta(days=1)
    rows = []
    balance = 0
    while day <= last_day:
        received = created[day]
        completed = resolved[day]
        balance += received - completed
        rows.append({
            "date": day, "created": received, "resolved": completed,
            "closed": closed[day], "net": received - completed,
            "cumulative_net": balance,
        })
        day += timedelta(days=1)
    return rows


def queue_summary(tickets, now):
    opened = [ticket for ticket in tickets if ticket.is_open]
    ages = []
    overdue_minutes = []
    reaction_overdue = 0
    without_assignee = 0
    by_assignee = Counter()
    age_bands = Counter()
    for ticket in opened:
        age = minutes_between(ticket.sla_started_at or ticket.created_at, now)
        if age is None:
            continue
        ages.append(age)
        if age < 60:
            age_bands["less_hour"] += 1
        elif age < 24 * 60:
            age_bands["less_day"] += 1
        elif age < 3 * 24 * 60:
            age_bands["less_three_days"] += 1
        else:
            age_bands["three_days_or_more"] += 1
        if ticket.sla_deadline and now >= ticket.sla_deadline:
            overdue_minutes.append((now - ticket.sla_deadline).total_seconds() / 60)
        if ticket.first_response_at is None and ticket.reaction_deadline and now >= ticket.reaction_deadline:
            reaction_overdue += 1
        if ticket.assignee_id is None:
            without_assignee += 1
        else:
            by_assignee[ticket.assignee_id] += 1
    loads = list(by_assignee.values())
    return {
        "total": len(opened), "unassigned": without_assignee,
        "resolution_overdue": len(overdue_minutes), "reaction_overdue": reaction_overdue,
        "age": distribution(ages), "overdue": distribution(overdue_minutes),
        "age_bands": dict(age_bands),
        "assigned_specialists": len(loads),
        "mean_assigned_load": sum(loads) / len(loads) if loads else None,
        "maximum_assigned_load": max(loads) if loads else None,
        "load_distribution": distribution(loads),
    }



def deadline_forecast(tickets, now):
    bands = Counter()
    remaining = []
    for ticket in tickets:
        if not ticket.is_open:
            continue
        if ticket.sla_deadline is None:
            bands["without_deadline"] += 1
            continue
        minutes = (ticket.sla_deadline - now).total_seconds() / 60
        if minutes <= 0:
            bands["overdue"] += 1
        elif minutes <= 60:
            bands["within_hour"] += 1
        elif minutes <= 4 * 60:
            bands["within_four_hours"] += 1
        elif minutes <= 24 * 60:
            bands["within_day"] += 1
        else:
            bands["later"] += 1
        if minutes > 0:
            remaining.append(minutes)
    total = sum(bands.values())
    result = dict(bands)
    result["total"] = total
    result["urgent"] = bands["overdue"] + bands["within_hour"]
    result["urgent_pct"] = percentage(result["urgent"], total)
    result["remaining"] = distribution(remaining)
    return result

def compare_periods(current, previous):
    rows = []
    for key, title in (
        ("total", "Поступило заявок"), ("open", "Открыто в когорте"),
        ("solved", "Решено в когорте"), ("unassigned", "Без исполнителя в когорте")):
        value = current[key]
        baseline = previous[key]
        change = value - baseline
        relative = 100 * change / baseline if baseline else None
        rows.append({
            "name": title, "current": value, "previous": baseline,
            "change": change, "change_pct": relative,
        })
    return rows


def quality_summary(tickets):
    counts = Counter()
    examples = defaultdict(list)
    for ticket in tickets:
        start = ticket.sla_started_at or ticket.created_at
        problems = []
        if ticket.created_at > start:
            problems.append("cycle_before_creation")
        if ticket.reaction_deadline and ticket.reaction_deadline < start:
            problems.append("reaction_before_cycle")
        if ticket.sla_deadline and ticket.sla_deadline < start:
            problems.append("deadline_before_cycle")
        if ticket.first_response_at and ticket.first_response_at < start:
            problems.append("response_before_cycle")
        if ticket.resolved_at and ticket.resolved_at < start:
            problems.append("resolution_before_cycle")
        if ticket.closed_at and ticket.resolved_at and ticket.closed_at < ticket.resolved_at:
            problems.append("closure_before_resolution")
        if ticket.status in (Ticket.Status.RESOLVED, Ticket.Status.CLOSED) and ticket.resolved_at is None:
            problems.append("missing_resolution_time")
        if ticket.status == Ticket.Status.CLOSED and ticket.closed_at is None:
            problems.append("missing_closure_time")
        if ticket.is_open and ticket.resolved_at is not None:
            problems.append("open_with_resolution_time")
        if ticket.rating is not None and not 1 <= ticket.rating <= 5:
            problems.append("invalid_rating")
        if ticket.first_response_at and ticket.resolved_at and ticket.first_response_at > ticket.resolved_at:
            problems.append("response_after_resolution")
        if ticket.is_open and ticket.rating is not None:
            problems.append("rating_on_open_ticket")
        for problem in problems:
            counts[problem] += 1
            if len(examples[problem]) < 10:
                examples[problem].append(ticket.pk)
    labels = {
        "cycle_before_creation": "Начало цикла раньше создания",
        "reaction_before_cycle": "Срок реакции раньше начала цикла",
        "deadline_before_cycle": "Срок решения раньше начала цикла",
        "response_before_cycle": "Ответ раньше начала цикла",
        "resolution_before_cycle": "Решение раньше начала цикла",
        "closure_before_resolution": "Закрытие раньше решения",
        "missing_resolution_time": "Отсутствует время решения",
        "missing_closure_time": "Отсутствует время закрытия",
        "open_with_resolution_time": "У открытой заявки сохранено время решения",
        "invalid_rating": "Оценка вне диапазона от 1 до 5",
        "response_after_resolution": "Первая реакция позже решения",
        "rating_on_open_ticket": "Оценка сохранена у открытой заявки",
    }
    return [
        {"code": code, "name": labels[code], "count": counts[code], "examples": examples[code]}
        for code in labels
    ]


def build_report(days=30, now=None):
    days, since, end = report_period(days, now)
    previous_start = since - timedelta(days=days)
    records = list(Ticket.objects.filter(
        Q(created_at__gte=previous_start) | Q(status__in=Ticket.OPEN_STATUSES)
        | Q(resolved_at__gte=since) | Q(closed_at__gte=since)
    ).filter(created_at__lt=end).select_related(
        "category__support_group", "priority", "author", "assignee",
    ))
    current = [ticket for ticket in records if since <= ticket.created_at < end]
    previous = [ticket for ticket in records if previous_start <= ticket.created_at < since]
    metrics = ticket_summary(current, end)
    earlier = ticket_summary(previous, end)
    queue = queue_summary(records, end)
    daily = daily_activity(records, since, end)
    categories = grouped_summary(current, lambda t: t.category_id, lambda t: t.category.name, end)
    groups = grouped_summary(current, lambda t: t.category.support_group_id,
                             lambda t: t.category.support_group.name, end)
    priorities = grouped_summary(current, lambda t: t.priority_id, lambda t: t.priority.name, end)
    channels = grouped_summary(current, lambda t: t.channel, lambda t: t.get_channel_display(), end)
    metrics["overdue"] = queue["resolution_overdue"]
    metrics["avg_minutes"] = metrics["lifetime"]["mean"]
    metrics["sla_pct"] = metrics["resolution_sla"].get("compliance_pct")
    metrics["kb_helped"] = sum(KBArticle.objects.values_list("helped", flat=True))
    metrics["by_category"] = [
        {"category__name": row["name"], "c": row["metrics"]["total"]} for row in categories]
    metrics["by_channel"] = [
        {"channel": row["id"], "c": row["metrics"]["total"]} for row in channels]
    metrics["auto_accuracy"] = sum(ticket.classifier_confidence >= 0.6 for ticket in current)
    return {
        "days": days, "since": since, "end": end, "tickets": current,
        "metrics": metrics, "queue": queue, "daily": daily,
        "categories": categories, "groups": groups, "priorities": priorities,
        "channels": channels, "comparison": compare_periods(metrics, earlier),
        "quality": quality_summary(current), "forecast": deadline_forecast(records, end),
    }
