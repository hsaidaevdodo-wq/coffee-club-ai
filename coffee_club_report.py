"""Coffee Club: daily read-only iiko report to a single Telegram chat."""
import json
import os
import sys
from uuid import UUID
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


IIKO = 'https://api-ru.iiko.services'
PLAN = Decimal('70000')


def api(url, payload, token=None, *, stage):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(url, data=json.dumps(payload).encode(), headers=headers)
    try:
        with urlopen(request, timeout=90) as response:
            return json.load(response, parse_float=Decimal)
    except HTTPError as exc:
        reason = ''
        if stage == 'iiko auth':
            try:
                with exc:
                    body = exc.read(16384).decode('utf-8', 'replace').lower()
            except Exception:
                body = ''
            try:
                request_id = str(UUID(json.loads(body)['correlationid']))
                if request_id not in payload.values():
                    reason = ' correlationId=' + request_id
            except (ValueError, KeyError, TypeError):
                pass
            if not body.strip():
                reason += ' (пустой ответ)'
            for marker, label in [
                ('clientsecret', 'упомянут clientSecret'),
                ('client secret', 'упомянут clientSecret'),
                ('appid', 'упомянут appId'),
                ('apikey', 'упомянут apiKey'),
                ('license for using the cloud api has expired', 'истекла лицензия Cloud API'),
                ('apilogin has been blocked', 'API-логин заблокирован'),
                ('apilogin is absent', 'отсутствует API-логин'),
                ('is not authorized', 'отказ в авторизации'),
                ('invalid_client', 'приложение не прошло авторизацию'),
            ]:
                if marker in body:
                    reason += ' — ' + label
                    break
        raise RuntimeError(f'{stage}: HTTP {exc.code}{reason}') from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError(f'{stage}: ошибка сети или формата ответа API') from None


def sales(date, org_id, token):
    day = date.isoformat()
    payload = {'reportType': 'SALES', 'filters': [
        {'name': 'OpenDate.Typed', 'filterType': 'DateRange',
         'periodType': 'CUSTOM', 'from': day, 'to': day,
         'includeLow': True, 'includeHigh': True},
        {'name': 'Organization.Id', 'filterType': 'IncludeValues', 'values': [org_id]},
        {'name': 'DeletedWithWriteoff', 'filterType': 'IncludeValues', 'values': ['NOT_DELETED']},
        {'name': 'OrderDeleted', 'filterType': 'IncludeValues', 'values': ['NOT_DELETED']}
    ], 'groupByRowFields': ['OpenDate.Typed'],
        'aggregateFields': ['DishDiscountSumInt', 'DishAmountInt'], 'buildSummary': True}
    response = api(IIKO + '/api/reporting/v1/olap/get', payload, token, stage=f'iiko sales {day}')
    rows = response.get('data')
    if not isinstance(rows, list):
        raise RuntimeError('В отчёте iiko отсутствует массив data')
    if not rows:
        return None
    if len(rows) != 1:
        raise RuntimeError('Получено неожиданное количество строк за один день')
    row = rows[0]
    if str(row.get('OpenDate.Typed', ''))[:10] != day:
        raise RuntimeError('Дата ответа не совпала с запрошенной')
    try:
        revenue = Decimal(str(row['DishDiscountSumInt']))
        quantity = Decimal(str(row['DishAmountInt']))
        if not revenue.is_finite() or not quantity.is_finite():
            raise ValueError()
        return revenue, quantity
    except (KeyError, InvalidOperation, ValueError):
        raise RuntimeError('Отсутствуют корректные показатели продаж') from None


def money(n):
    return f'{n:,.2f}'.replace(',', ' ').replace('.', ',') + ' ₽'


def report(date, current, prior):
    result = [f'☕ Coffee Club | {date:%d.%m.%Y}']
    if current is None:
        return '\n'.join(result + ['iiko вернул пустой отчёт. Выручка не подтверждена.'])
    revenue, quantity = current
    result += [f'Выручка после скидок: {money(revenue)}',
               f'Продано товарных единиц: {quantity.normalize():f}',
               f'План: {money(PLAN)}',
               f'Выполнение плана: {revenue / PLAN * 100:.1f}%',
               f'Отклонение от плана: {money(revenue - PLAN)}']
    if prior is not None:
        result.append(f'Изменение к предыдущему дню: {money(revenue - prior[0])}')
        if prior[0] > 0:
            result.append(f'Динамика: {(revenue / prior[0] - 1) * 100:+.1f}%')
    else:
        result.append('Нет подтверждённых данных за предыдущий день.')
    return '\n'.join(result)


def main():
    keys = ['IIKO_APP_ID', 'IIKO_CLIENT_SECRET', 'IIKO_API_KEY',
            'IIKO_ORG_ID', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID']
    cfg = {key: os.environ.get(key, '').strip() for key in keys}
    if missing := [key for key in keys if not cfg[key]]:
        raise RuntimeError('Не заданы переменные: ' + ', '.join(missing))
    if not cfg['TELEGRAM_CHAT_ID'].isdigit():
        raise RuntimeError('Нужен числовой ID личного Telegram-чата')
    date = datetime.now(ZoneInfo('Europe/Moscow')).date() - timedelta(days=1)
    for key in keys[:3]:
        value = cfg[key]
        if '***' in value or value[0] in ('"', "'") or any(c.isspace() for c in value):
            raise RuntimeError('Проверьте кавычки, пробелы или маску в ' + key)
    if len({cfg[k] for k in keys[:3]}) != 3 or cfg[keys[0]] == cfg[keys[3]]:
        raise RuntimeError('Повторяются значения параметров iiko')
    try:
        UUID(cfg[keys[0]])
    except ValueError:
        raise RuntimeError('Неверный формат IIKO_APP_ID') from None
    response = api(IIKO + '/api/v2/access_token', {
        'appId': cfg[keys[0]], 'clientSecret': cfg[keys[1]], 'apiKey': cfg[keys[2]]}, stage='iiko auth')
    token = response.get('token')
    if not isinstance(token, str) or not token:
        raise RuntimeError('iiko не выдал токен')
    current = sales(date, cfg[keys[3]], token)
    prior = sales(date - timedelta(days=1), cfg[keys[3]], token)
    message = report(date, current, prior)
    sent = api('https://api.telegram.org/bot' + cfg[keys[4]] + '/sendMessage', {
        'chat_id': int(cfg[keys[5]]), 'text': message}, stage='Telegram sendMessage')
    if sent.get('ok') is not True:
        raise RuntimeError('Telegram не подтвердил доставку')
    print('Отчёт отправлен:', date.isoformat())


if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test']:
        day = datetime(2026, 12, 23).date()
        sample = report(day, (Decimal('73999'), Decimal('369')), None)
        assert '73 999,00 ₽' in sample and '105.7%' in sample
        assert '369' in sample and '3 999,00 ₽' in sample
        assert 'не подтверждена' in report(day, None, None)
        print('Самопроверка пройдена; внешние API не вызывались.')
    else:
        try:
            main()
        except RuntimeError as exc:
            sys.exit(str(exc))
