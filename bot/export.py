from collections import defaultdict
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from bot.billing import MANUAL, PAID, PLANS, TRIAL, plan_title

DATETIME_FORMAT = 'DD.MM.YYYY HH:MM'
RUBLES_FORMAT = '#,##0.00 "₽"'
MAX_WIDTH = 50
HEADER_FILL = PatternFill('solid', start_color='E7E9EC')
ROLES = {'guest': 'Гость', 'tester': 'С доступом', 'blocked': 'Заблокирован'}
SOURCES = {TRIAL: 'Пробный', PAID: 'Оплата', MANUAL: 'Выдано админом'}
STATUSES = {
    'blocked': 'Заблокирован', 'admin': 'Админ', 'paid': 'Подписка', 'trial': 'Пробный', 'member': 'С доступом',
    'expired': 'Доступ закончился', 'ended': 'Подписка закончилась', 'guest': 'Без доступа',
}


def access_end(user: dict):
    if user.get('status') == 'admin':
        return 'навсегда'
    if user.get('role') == 'tester':
        return user.get('access_until') or 'навсегда'
    return None


def moment(value):
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value).replace(microsecond=0)
        except ValueError:
            return value
    return value or None


def yes_no(value) -> str:
    return 'Да' if value else 'Нет'


def action_title(action) -> str:
    if action == TRIAL:
        return 'Пробный период'
    parts = str(action).split()
    if len(parts) in (2, 3) and parts[0] == 'оплата' and parts[1] in PLANS:
        return f'Оплата: {plan_title(parts[1])}'
    return action


def rubles(amount, currency):
    return amount / 100 if currency == 'RUB' else amount


def shown_width(cell) -> int:
    if cell.value is None:
        return 0
    return len(DATETIME_FORMAT) if isinstance(cell.value, datetime) else len(str(cell.value))


def build_workbook(
    users: list[dict],
    subscriptions: list[tuple],
    payments: list[tuple],
    log_rows: list[tuple],
    money: bool = True,
) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)

    def add_sheet(name, headers, rows, moments=(), money=()):
        sheet = workbook.create_sheet(name)
        sheet.append(headers)
        for row in rows:
            sheet.append([moment(value) if index in moments else value for index, value in enumerate(row)])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.fill = HEADER_FILL
            cell.alignment = Alignment(vertical='center')
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if cell.data_type == 'f':
                    cell.data_type = 's'
                    cell.quotePrefix = True
                if cell.column - 1 in moments and isinstance(cell.value, datetime):
                    cell.number_format = DATETIME_FORMAT
                elif cell.column - 1 in money and isinstance(cell.value, (int, float)):
                    cell.number_format = RUBLES_FORMAT
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for column in sheet.columns:
            width = max(map(shown_width, column))
            sheet.column_dimensions[get_column_letter(column[0].column)].width = min(width + 3, MAX_WIDTH)
        return sheet

    if not money:
        add_sheet(
            'Пользователи',
            ('ID', 'Имя', 'Ник', 'Статус', 'Подписка до', 'Доступ до', 'Города', 'Поисков', 'Находок', 'Роль', 'Пауза',
             'Настроен', 'Пришёл', 'Был'),
            (
                (
                    user.get('id'), user.get('name'), user.get('username'),
                    STATUSES.get(user.get('status'), user.get('status')), user.get('ends_at'), access_end(user),
                    ', '.join(user.get('cities', ())), user.get('searches', 0), user.get('found', 0),
                    ROLES.get(user.get('role'), user.get('role')), yes_no(user.get('paused')),
                    yes_no(user.get('onboarded')), user.get('joined_at'), user.get('seen_at'),
                )
                for user in users
            ),
            moments=(4, 5, 12, 13),
        )
        output = BytesIO()
        workbook.save(output)
        return output.getvalue()
    add_sheet(
        'Пользователи',
        (
            'ID', 'Имя', 'Ник', 'Статус', 'Подписка до', 'Доступ до', 'Промокоды', 'Города', 'Поисков', 'Находок',
            'Пригласил (ID)', 'Роль', 'Пауза', 'Настроен', 'Пришёл', 'Был',
        ),
        (
            (
                user.get('id'), user.get('name'), user.get('username'),
                STATUSES.get(user.get('status'), user.get('status')), user.get('ends_at'), access_end(user),
                ', '.join(sorted(user.get('promos', ()))),
                ', '.join(user.get('cities', ())), user.get('searches', 0), user.get('found', 0),
                user.get('referrer'), ROLES.get(user.get('role'), user.get('role')), yes_no(user.get('paused')),
                yes_no(user.get('onboarded')), user.get('joined_at'), user.get('seen_at'),
            )
            for user in users
        ),
        moments=(4, 5, 14, 15),
    )
    add_sheet(
        'Подписки',
        ('ID', 'Источник', 'Начало', 'Конец', 'Пробный использован'),
        ((row[0], SOURCES.get(row[1], row[1]), row[2], row[3], yes_no(row[4])) for row in subscriptions),
        moments=(2, 3),
    )
    sheet = add_sheet(
        'Платежи',
        (
            'Дата', 'ID', 'Срок', 'Сумма', 'Валюта', 'Номер Telegram', 'Номер платёжки', 'Было до', 'Стало до',
            'Промокод',
        ),
        (
            (row[0], row[1], PLANS.get(row[2], (row[2],))[0], rubles(row[3], row[4]))
            + row[4:10]
            for row in payments
        ),
        moments=(0, 7, 8),
    )
    for line, row in enumerate(payments, 2):
        if row[4] == 'RUB':
            sheet.cell(line, 4).number_format = RUBLES_FORMAT
    add_sheet(
        'История',
        ('Когда', 'ID', 'Действие', 'Срок', 'Кто (ID)'),
        ((row[0], row[1], action_title(row[2])) + tuple(row[3:]) for row in log_rows),
        moments=(0, 3),
    )

    monthly = defaultdict(lambda: [0, 0])
    for paid_at, _, _, amount, currency, *_ in payments:
        if currency == 'RUB':
            totals = monthly[paid_at[:7]]
            totals[0] += 1
            totals[1] += amount
    add_sheet(
        'Итоги по месяцам',
        ('Месяц', 'Платежей', 'Сумма'),
        ((month, count, amount / 100) for month, (count, amount) in sorted(monthly.items())),
        money=(2,),
    )
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
