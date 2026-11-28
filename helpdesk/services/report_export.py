"""Формирование Excel по результатам общих расчётов отчёта."""
from io import BytesIO

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE


def append_row(sheet, values):
    sheet.append([ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values])
    for cell in sheet[sheet.max_row]:
        # Пользовательские строки сохраняются текстом, включая начальный знак "=".
        if isinstance(cell.value, str):
            cell.data_type = "s"


def metric_sheet(workbook, title, headings, rows):
    sheet = workbook.create_sheet(title)
    append_row(sheet, headings)
    for row in rows:
        append_row(sheet, row)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for index in range(1, sheet.max_column + 1):
        sheet.column_dimensions[get_column_letter(index)].width = 23
    sheet.column_dimensions["A"].width = 43
    return sheet


def date_value(value):
    return timezone.localtime(value).replace(tzinfo=None) if value else None


def export_workbook(report):
    workbook = Workbook()
    workbook.remove(workbook.active)
    tickets = []
    for ticket in sorted(report["tickets"], key=lambda item: (item.created_at, item.pk)):
        duration = ticket.resolution_minutes()
        sla = ""
        if ticket.resolved_at and ticket.sla_deadline:
            sla = "да" if ticket.resolved_at <= ticket.sla_deadline else "нет"
        tickets.append([
            ticket.pk, ticket.title, ticket.category.name, ticket.priority.name,
            ticket.get_status_display(), ticket.get_channel_display(),
            ticket.author.get_full_name(), ticket.assignee.get_full_name() if ticket.assignee else "",
            date_value(ticket.created_at), date_value(ticket.resolved_at), date_value(ticket.sla_deadline),
            sla, round(duration) if duration is not None else None, ticket.rating,
        ])
    sheet = metric_sheet(workbook, "Заявки",
        ["№", "Тема", "Категория", "Приоритет", "Статус", "Канал", "Автор", "Исполнитель",
         "Создана", "Решена", "Срок SLA", "SLA соблюдён", "Время решения, мин", "Оценка"], tickets)
    for row in sheet.iter_rows(min_row=2, min_col=9, max_col=11):
        for cell in row:
            cell.number_format = "DD.MM.YYYY HH:MM"
    metrics = report["metrics"]
    metric_sheet(workbook, "Сводка", ["Показатель", "Значение"], [
        ["Период, дней", report["days"]], ["Всего заявок", metrics["total"]],
        ["Открыто", metrics["open"]], ["Просрочено сейчас", metrics["overdue"]],
        ["Среднее время решения, мин", metrics["avg_minutes"]],
        ["Соблюдение SLA, %", metrics["sla_pct"]], ["Средняя оценка", metrics["rating"]],
        ["Отметки «Помогло», накопительно", metrics["kb_helped"]],
        ["Средняя реакция, мин", metrics["response"]["mean"]],
        ["Медиана реакции, мин", metrics["response"]["median"]],
        ["P90 реакции, мин", metrics["response"]["p90"]],
        ["Среднее решение текущего цикла, мин", metrics["cycle"]["mean"]],
        ["Медиана решения текущего цикла, мин", metrics["cycle"]["median"]],
        ["P90 решения текущего цикла, мин", metrics["cycle"]["p90"]],
        ["Соблюдение реакции, %", metrics["reaction_sla"].get("compliance_pct")],
        ["Охват оценками, %", metrics["rating_coverage_pct"]],
    ])
    metric_sheet(workbook, "Время", ["Выборка", "Число", "Сумма, мин", "Среднее", "Минимум",
        "Максимум", "Медиана", "P90", "P95", "Станд. отклонение", "Коэф. вариации, %"],
        [[title] + [metrics[key][field] for field in (
            "count", "total", "mean", "minimum", "maximum", "median", "p90", "p95", "deviation", "variation_pct")]
         for key, title in (("response", "Первая реакция"), ("cycle", "Решение текущего цикла"),
                            ("lifetime", "Решение от создания"), ("closing", "От решения до закрытия"))])
    metric_sheet(workbook, "Оценки", ["Балл", "Число оценок"],
        [[value, count] for value, count in metrics["rating_counts"].items()])
    metric_sheet(workbook, "SLA", ["Показатель", "Первая реакция", "Решение"], [
        [label, metrics["reaction_sla"].get(key, 0), metrics["resolution_sla"].get(key, 0)]
        for key, label in (
            ("completed", "Завершено с корректным нормативом"), ("on_time", "В срок"),
            ("late", "С нарушением"), ("pending", "Ожидают завершения"),
            ("overdue_now", "Ожидают с просрочкой"), ("without_deadline", "Без норматива"),
            ("invalid_deadline", "Ошибка в сроке"), ("invalid_completion", "Ошибка времени завершения"),
            ("finished_without_completion", "Завершён статус без отметки времени"),
        )
    ])
    for key, title in (("groups", "Группы"), ("categories", "Категории"),
                       ("priorities", "Приоритеты"), ("channels", "Каналы")):
        metric_sheet(workbook, title,
            ["Наименование", "Всего", "Доля, %", "Открыто", "Без исполнителя",
             "Средняя реакция, мин", "P90 решения цикла, мин", "SLA решения, %"],
            [[row["name"], row["metrics"]["total"], row["share_pct"], row["metrics"]["open"],
              row["metrics"]["unassigned"], row["metrics"]["response"]["mean"],
              row["metrics"]["cycle"]["p90"], row["metrics"]["resolution_sla"].get("compliance_pct")]
             for row in report[key]])
    metric_sheet(workbook, "Динамика", ["Дата", "Поступило", "Решено", "Закрыто", "Разность", "Разность накопительно"],
        [[row["date"].isoformat(), row["created"], row["resolved"], row["closed"],
          row["net"], row["cumulative_net"]] for row in report["daily"]])
    metric_sheet(workbook, "Сравнение периодов",
        ["Показатель", "Текущая когорта", "Предыдущая когорта", "Изменение", "Изменение, %"],
        [[row["name"], row["current"], row["previous"], row["change"], row["change_pct"]]
         for row in report["comparison"]])
    queue = report["queue"]
    forecast = report["forecast"]
    metric_sheet(workbook, "Очередь", ["Показатель", "Значение"], [
        ["Открыто во всей очереди", queue["total"]],
        ["Без исполнителя", queue["unassigned"]],
        ["Просрочена реакция", queue["reaction_overdue"]],
        ["Просрочено решение", queue["resolution_overdue"]],
        ["Средний возраст цикла, мин", queue["age"]["mean"]],
        ["P90 возраста цикла, мин", queue["age"]["p90"]],
        ["Средняя просрочка, мин", queue["overdue"]["mean"]],
        ["Решение в течение часа", forecast.get("within_hour", 0)],
        ["Решение позже часа, до четырёх часов", forecast.get("within_four_hours", 0)],
        ["Решение позже четырёх часов, до суток", forecast.get("within_day", 0)],
        ["Решение позже суток", forecast.get("later", 0)],
        ["Без срока решения", forecast.get("without_deadline", 0)],
    ])
    metric_sheet(workbook, "Качество данных", ["Проверка", "Нарушений", "Примеры номеров"],
        [[row["name"], row["count"], ", ".join(map(str, row["examples"]))] for row in report["quality"]])
    metric_sheet(workbook, "Правила расчёта", ["Правило", "Описание"], [
        ["Выборка", "Заявки, созданные от начала периода включительно до конца периода исключительно."],
        ["Состояние", "Статусы и показатели когорт отражают состояние на момент формирования отчёта."],
        ["Очередь", "Все открытые заявки, включая созданные до начала периода."],
        ["Время решения", "От создания заявки до последнего решения."],
        ["Время цикла", "От начала последнего цикла SLA до последнего решения."],
        ["Реакция", "От начала текущего цикла до первого ответа в нём."],
        ["SLA", "Только корректные сроки и завершения. При отсутствии данных доля не вычисляется."],
        ["Перцентили", "Линейная интерполяция между соседними значениями упорядоченной выборки."],
        ["Динамика", "События за период, включая решения ранее созданных заявок."],
        ["Разность накопительно", "Сумма поступлений минус решения за период; это не размер очереди."],
        ["Повторные циклы", "Динамика использует текущие отметки карточки; прежние решения после возврата не восстанавливаются."],
        ["Пропуски", "Отсутствующее значение не заменяется нулём."],
    ])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
