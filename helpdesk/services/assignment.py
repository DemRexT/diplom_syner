"""Назначение по открытой нагрузке, затем по давности последнего назначения."""
from django.contrib.auth import get_user_model
from django.db.models import Count, Max, Q
from django.db import connection

from helpdesk.models import Profile, Ticket


def lock_assignment():
    """Блокировка PostgreSQL удерживается до завершения транзакции назначения."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [73192001])


def pick_assignee(category):
    lock_assignment()
    User = get_user_model()
    candidates = (
        User.objects.filter(
            is_active=True,
            profile__role=Profile.Role.SPECIALIST,
            profile__support_group=category.support_group,
        )
        .annotate(
            open_count=Count(
                "assigned_tickets",
                filter=Q(assigned_tickets__status__in=Ticket.OPEN_STATUSES),
            ),
            last_assigned=Max("assigned_tickets__created_at"),
        )
    )
    candidates = list(candidates)
    if not candidates:
        return None, 0
    # При равной нагрузке приоритет у специалиста без предыдущих назначений.
    candidates.sort(key=lambda u: (u.open_count, u.last_assigned.timestamp() if u.last_assigned else 0, u.pk))
    best = candidates[0]
    return best, best.open_count


def workload():
    User = get_user_model()
    return (
        User.objects.filter(is_active=True, profile__role=Profile.Role.SPECIALIST)
        .annotate(open_count=Count("assigned_tickets", filter=Q(assigned_tickets__status__in=Ticket.OPEN_STATUSES)))
        .order_by("-open_count", "last_name")
    )
