from datetime import datetime
from io import BytesIO

from openpyxl import load_workbook

from bot.export import build_workbook


def sample():
    users = [{
        'id': 1, 'name': '=HYPERLINK("http://x","go")', 'username': '@user', 'joined_at': '2026-01-01T10:00:00',
        'seen_at': '2026-02-01T11:30:15.434789', 'role': 'guest', 'paused': False, 'onboarded': True,
        'ends_at': '2026-03-01T12:00:00', 'promos': ['ZED', 'ABC'], 'status': 'paid',
        'cities': ['Краснодар', 'Ставрополь'], 'searches': 2, 'found': 7, 'referrer': 2,
    }, {
        'id': 2, 'name': 'Bob', 'username': None, 'joined_at': '2026-01-05T09:00:00',
        'seen_at': '', 'role': 'blocked', 'paused': True, 'onboarded': False, 'ends_at': '', 'status': 'blocked',
    }]
    subscriptions = [(1, 'paid', '2026-01-01T10:00:00', '2026-03-01T12:00:00', True),
                     (2, 'manual', '2026-01-01T10:00:00', '2026-01-02T12:00:00', False)]
    payments = [
        ('2026-02-02T10:00:00', 1, 'month', 12550, 'RUB', 'tg1', 'p1', None, '2026-03-01T12:00:00', 'ABC'),
        ('2026-01-02T10:00:00', 1, 'week', 5000, 'RUB', 'tg2', 'p2', None, '2026-01-09T12:00:00', ''),
        ('2026-02-03T10:00:00', 1, 'day', 99, 'USD', 'tg3', 'p3', None, '2026-02-04T12:00:00', ''),
    ]
    history = [('2026-01-01T10:00:00', 1, 'trial', '2026-01-02T10:00:00', 1),
               ('2026-01-03T10:00:00', 1, 'оплата week base', '2026-01-09T10:00:00', 1)]
    return build_workbook(users, subscriptions, payments, history)


def test_every_sheet_is_filterable_frozen_and_styled():
    workbook = load_workbook(BytesIO(sample()))
    assert workbook.sheetnames == ['Пользователи', 'Подписки', 'Платежи', 'История', 'Итоги по месяцам']
    for sheet in workbook:
        assert sheet.freeze_panes == 'A2'
        assert sheet.auto_filter.ref == f'A1:{sheet.cell(1, sheet.max_column).column_letter}{sheet.max_row}'
        assert all(cell.font.bold and cell.fill.fill_type == 'solid' for cell in sheet[1])
        for column in sheet.columns:
            assert 2 <= sheet.column_dimensions[column[0].column_letter].width <= 50


def test_dates_are_real_datetimes_and_money_is_numbers():
    workbook = load_workbook(BytesIO(sample()))
    people = workbook['Пользователи']
    assert people['O2'].value == datetime(2026, 1, 1, 10, 0, 0)
    assert people['P2'].value == datetime(2026, 2, 1, 11, 30, 15)
    assert people['E2'].value == datetime(2026, 3, 1, 12, 0, 0)
    assert people['P3'].value is None and people['E3'].value is None
    assert people['O2'].number_format == 'DD.MM.YYYY HH:MM'
    payments = workbook['Платежи']
    assert isinstance(payments['A2'].value, datetime) and isinstance(payments['I2'].value, datetime)
    assert payments['H2'].value is None
    assert payments['D2'].value == 125.5 and '₽' in payments['D2'].number_format
    assert payments['D4'].value == 99 and '₽' not in payments['D4'].number_format
    months = workbook['Итоги по месяцам']
    assert [c.value for c in months[3]] == ['2026-02', 1, 125.5] and '₽' in months['C3'].number_format
    assert isinstance(workbook['Подписки']['C2'].value, datetime) and isinstance(workbook['История']['D2'].value, datetime)


def test_statuses_are_words_and_flags_are_yes_no():
    workbook = load_workbook(BytesIO(sample()))
    assert [c.value for c in workbook['Пользователи'][1]] == [
        'ID', 'Имя', 'Ник', 'Статус', 'Подписка до', 'Доступ до', 'Промокоды', 'Города', 'Поисков', 'Находок',
        'Пригласил (ID)', 'Роль', 'Пауза', 'Настроен', 'Пришёл', 'Был',
    ]
    first, second = ([c.value for c in workbook['Пользователи'][n]] for n in (2, 3))
    assert first[3:14] == ['Подписка', datetime(2026, 3, 1, 12), None, 'ABC, ZED', 'Краснодар, Ставрополь', 2, 7, 2,
                           'Гость', 'Нет', 'Да']
    assert second[3] == 'Заблокирован' and second[11:14] == ['Заблокирован', 'Да', 'Нет']
    assert [c.value for c in workbook['Подписки'][2]][1:] == ['Оплата', datetime(2026, 1, 1, 10), datetime(2026, 3, 1, 12), 'Да']
    assert [c.value for c in workbook['Подписки'][3]][1] == 'Выдано админом'
    assert [c.value for c in workbook['История']['C']][1:] == ['Пробный период', 'Оплата: 1 неделя']
    assert [c.value for c in workbook['Платежи']['C']][1:] == ['1 месяц', '1 неделя', '1 день']


def test_attacker_names_never_become_formulas():
    users = [{'id': n, 'name': name, 'username': name, 'status': 'guest', 'role': 'guest'}
             for n, name in enumerate(('=HYPERLINK("http://x")', '+1+1', '-2', '@SUM(A1)', '=1+1'), 1)]
    workbook = load_workbook(BytesIO(build_workbook(users, [], [], [('2026-01-01T10:00:00', 1, '=cmd', None, 1)])))
    for sheet in workbook:
        assert all(cell.data_type != 'f' for row in sheet.iter_rows() for cell in row)
    names = [workbook['Пользователи'].cell(n, 2).value for n in range(2, 7)]
    assert names == [u['name'] for u in users]
    assert workbook['Пользователи']['B2'].data_type == 's' and workbook['История']['C2'].data_type == 's'


def test_empty_workbook():
    workbook = load_workbook(BytesIO(build_workbook([], [], [], [])))
    assert all(sheet.max_row == 1 for sheet in workbook)


def test_every_status_has_a_word_and_access_has_its_end():
    statuses = ('admin', 'paid', 'trial', 'member', 'expired', 'ended', 'guest', 'blocked')
    users = [{'id': n, 'status': status, 'role': 'tester' if status in ('member', 'expired') else 'guest',
              'access_until': '2026-12-01T10:00:00' if status == 'expired' else None} for n, status in enumerate(statuses, 1)]
    sheet = load_workbook(BytesIO(build_workbook(users, [], [], [])))['Пользователи']
    assert [sheet.cell(n, 4).value for n in range(2, 10)] == ['Админ', 'Подписка', 'Пробный', 'С доступом', 'Доступ закончился',
                                                              'Подписка закончилась', 'Без доступа', 'Заблокирован']
    assert [sheet.cell(n, 6).value for n in range(2, 10)] == ['навсегда', None, None, 'навсегда', datetime(2026, 12, 1, 10),
                                                              None, None, None]
