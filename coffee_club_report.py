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


def query_sales(date, end, org_id, token, groups, fields):
    day = date.isoformat()
    payload = {'reportType': 'SALES', 'filters': [
        {'name': 'OpenDate.Typed', 'filterType': 'DateRange',
         'periodType': 'CUSTOM', 'from': day, 'to': end.isoformat(),
         'includeLow': True, 'includeHigh': True},
        {'name': 'Organization.Id', 'filterType': 'IncludeValues', 'values': [org_id]},
        {'name': 'DeletedWithWriteoff', 'filterType': 'IncludeValues', 'values': ['NOT_DELETED']},
        {'name': 'OrderDeleted', 'filterType': 'IncludeValues', 'values': ['NOT_DELETED']}
    ], 'groupByRowFields': groups,
        'aggregateFields': fields, 'buildSummary': False}
    response = api(IIKO + '/api/reporting/v1/olap/get', payload, token, stage=f'iiko sales {day}')
    rows = response.get('data')
    if not isinstance(rows, list):
        raise RuntimeError('В отчёте iiko отсутствует массив data')
    return rows


def sales(date, org_id, token):
    day = date.isoformat()
    rows = query_sales(date, date, org_id, token, ['OpenDate.Typed'],
                       ['DishDiscountSumInt', 'DishAmountInt'])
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


def numeric(row, key):
    value = Decimal(str(row[key]))
    if not value.is_finite():
        raise ValueError('Invalid metric')
    return value


def period_report(first, last, org, token, *, current=False, top_only=False):
    if last < first or (last - first).days > 31:
        raise ValueError('Invalid dates')
    days = (last - first).days + 1
    label = f'{last:%d.%m.%Y}' if days == 1 else f'{first:%d.%m.%Y} – {last:%d.%m.%Y}'
    lines = ['☕ Coffee Club | ' + label]
    if current:
        lines.append(datetime.now(ZoneInfo('Europe/Moscow')).strftime('На %H:%M МСК · день ещё идёт'))
    if not top_only:
        fields = ['DishDiscountSumInt', 'DishAmountInt', 'UniqOrderId']
        rows = query_sales(first, last, org, token, ['OpenDate.Typed'], fields)
        if not rows:
            return '\n'.join(lines + ['iiko не вернул данные о продажах.'])
        seen = set()
        revenue = quantity = orders = Decimal(0)
        for row in rows:
            day = datetime.fromisoformat(str(row['OpenDate.Typed'])[:10]).date()
            if not first <= day <= last or day in seen:
                raise ValueError('Unexpected sales date')
            seen.add(day)
            revenue += numeric(row, fields[0])
            quantity += numeric(row, fields[1])
            count = numeric(row, fields[2])
            if count < 0 or count != int(count):
                raise ValueError('Invalid check count')
            orders += count
        goal = PLAN * days
        lines += [f'Выручка после скидок: {money(revenue)}',
                  f'Заказов (чеков): {int(orders)}',
                  'Средний чек: ' + (money(revenue / orders) if orders else 'нет данных'),
                  f'Продано товарных единиц: {quantity.normalize():f}',
                  f'План: {money(goal)}', f'Выполнение плана: {revenue / goal * 100:.1f}%',
                  f'Отклонение от плана: {money(revenue - goal)}']
        if len(seen) < days:
            lines.append(f'Дней с данными: {len(seen)} из {days}.')
        if days == 1 and not current:
            prior = sales(last - timedelta(days=1), org, token)
            if prior is not None:
                lines.append('Изменение к предыдущему дню: ' + money(revenue - prior[0]))
                if prior[0] > 0:
                    lines.append(f'Динамика: {(revenue / prior[0] - 1) * 100:+.1f}%')
    try:
        rows = query_sales(first, last, org, token, ['DishName'], ['DishAmountInt', 'DishDiscountSumInt'])
        items = {}
        for row in rows:
            name = ' '.join(str(row.get('DishName') or '').split())
            if not name or name.casefold() in {'в зал', 'стандартное', 'с собой сэндвич'}:
                continue
            if numeric(row, 'DishDiscountSumInt') > 0:
                items[name] = items.get(name, Decimal(0)) + numeric(row, 'DishAmountInt')
        ranked = sorted(((k, v) for k, v in items.items() if v > 0),
                        key=lambda item: (-item[1], item[0].casefold()))
        lines += ['', '🏆 Топ-10 по количеству · позиции с выручкой']
        for i, (name, amount) in enumerate(ranked[:10], 1):
            lines.append(f'{i}. {name[:95]} — {amount.normalize():f}')
        if not ranked:
            lines.append('Нет данных по позициям.')
    except (RuntimeError, ValueError, KeyError, InvalidOperation) as error:
        print('Ranking unavailable:', type(error).__name__, flush=True)
        lines.append('Рейтинг позиций временно недоступен.')
    return '\n'.join(lines)


DAY = timedelta(days=1)
METRICS = ['DishDiscountSumInt', 'UniqOrderId']


def totals(rows):
    sales_sum = checks = Decimal(0)
    for row in rows:
        sales_sum += numeric(row, METRICS[0])
        n = numeric(row, METRICS[1])
        if n < 0 or int(n) != n:
            raise ValueError('Invalid count')
        checks += n
    return sales_sum, int(checks)


def avg(pair):
    return pair[0] / pair[1] if pair[1] else None


def summary(pair):
    check = avg(pair)
    return f'{money(pair[0])} · {pair[1]} чек. · ' + (money(check) if check is not None else '—')


def change(a, b):
    if a is None or b is None or b <= 0:
        return 'нет базы'
    return f'{(a/b-1)*100:+.1f}%'


def compare_dates(end, month):
    if month:
        start = end.replace(day=1)
        prev_end = start - DAY
        before = prev_end.replace(day=1)
        span = min(end.day, prev_end.day) - 1
    else:
        start = end - DAY * end.weekday()
        before = start - DAY * 7
        span = end.weekday()
    return start, start + DAY * span, before, before + DAY * span


def compare_period(end, month, org, token):
    a, b, c, d = compare_dates(end, month)
    result = ['📆 Месяц' if month else '📆 Неделя']
    pairs = []
    for start, stop in [(a, b), (c, d)]:
        label = f'{start:%d.%m.%y}–{stop:%d.%m.%y}'
        rows = query_sales(start, stop, org, token, ['OpenDate.Typed'], METRICS)
        expected = {(start + DAY*i).isoformat() for i in range((stop-start).days+1)}
        if len(rows) != len(expected) or {str(r['OpenDate.Typed'])[:10] for r in rows} != expected:
            result.append(label + ' · данные неполные, сравнение пропущено')
            return result
        pair = totals(rows)
        pairs.append(pair)
        result.extend([label, summary(pair)])
    now, old = pairs
    result += [f'Выручка {change(now[0], old[0])} · чеки {change(Decimal(now[1]), old[1])}',
               'Средний чек ' + change(avg(now), avg(old))]
    return result


def channel(value):
    label = ' '.join(str(value or '').split())
    low = label.casefold()
    if any(w in low for w in ('самовывоз', 'навынос', 'с собой', 'pickup', 'pick-up', 'pick up', 'takeaway', 'take-out', 'takeout', 'byclient')):
        return 'Самовывоз'
    if any(w in low for w in ('доставк', 'курьер', 'delivery', 'courier')):
        return 'Доставка'
    if low in ('зал', 'в зале', 'в зал', 'в ресторане', 'обслуживание в зале', 'dine-in', 'dinein', 'dine-in order', 'заказ в зале'):
        return 'Зал'
    return 'Уточнить: ' + (label[:45] or 'без типа')


def breakdown(end, org, token, hours):
    name = 'HourOpen' if hours else 'OrderType'
    rows = query_sales(end, end, org, token, [name], METRICS)
    if not rows:
        return 'За этот день нет данных iiko.'
    reference = totals(query_sales(end, end, org, token, ['OpenDate.Typed'], METRICS))
    if totals(rows) != reference:
        return 'Разбивка не совпала с итогом дня. Запроси её позже.'
    groups = {}
    for row in rows:
        if hours:
            key = int(str(row[name]).split(':')[0])
            if not 0 <= key < 24:
                raise ValueError('Unexpected hour')
        else:
            key = channel(row.get(name))
        groups.setdefault(key, []).append(row)
    data = {k: totals(v) for k,v in groups.items()}
    title = '🕐 Часы открытия заказов' if hours else '🛍 Каналы по типу заказа iiko'
    result = [f'{title} · {end:%d.%m.%Y}', 'Выручка · чеки · средний чек']
    if hours:
        best = max(data, key=lambda k: data[k][0])
        low = min(data, key=lambda k: data[k][0])
        result.append(f'По выручке среди часов с данными: пик {best:02}:00, минимум {low:02}:00.')
        result.extend(f'{k:02}:00 · {summary(data[k])}' for k in sorted(data))
    else:
        for k in ('Зал', 'Доставка', 'Самовывоз'):
            result.append(k + ' · ' + (summary(data[k]) if k in data else 'нет отдельных данных'))
        if any(str(r.get(name)).casefold() == 'dine-in order' for r in rows):
            result.append('Тип Dine-In Order учтён как зал. Если на кассе так же пробивают заказы с собой, разделить их по типу нельзя.')
        result.extend(k + ' · ' + summary(p) for k,p in data.items() if k.startswith('Уточнить'))
    result.append('Итого · ' + summary(reference))
    return '\n'.join(result)


def advice(end, org, token):
    from math import ceil
    before = end - 7 * DAY
    rows = query_sales(before, end, org, token, ['OpenDate.Typed'], METRICS)
    days = {str(r['OpenDate.Typed'])[:10]: totals([r]) for r in rows}
    now, old = days.get(end.isoformat()), days.get(before.isoformat())
    if len(days) != len(rows) or not now or not avg(now) or avg(now) < 0:
        return 'Недостаточно данных для рекомендаций.'
    result = [f'💡 Рекомендации · {end:%d.%m.%Y}']
    if now[0] < PLAN:
        result.append(f'До плана {money(PLAN)} не хватило {money(PLAN-now[0])}. При том же среднем чеке нужно ещё {ceil((PLAN-now[0])/avg(now))} чеков.')
    else:
        result.append('План выполнен. Сверх плана ' + money(now[0]-PLAN) + '.')
    if not old or not avg(old) or avg(old) < 0:
        result.append('Для сравнения с прошлой неделей не хватает данных.')
    else:
        result.append(f'К {before:%d.%m.%Y} · выручка {change(now[0],old[0])} · чеки {change(Decimal(now[1]),old[1])} · средний чек {change(avg(now),avg(old))}.')
        if now[1] < old[1]:
            result.append('Чеков меньше. Сверь часы работы и доступность доставки. В слабый час протестируй предложение для повторного визита и сравни число чеков в тот же час через неделю.')
        if avg(now) < avg(old):
            result.append('Средний чек снизился. Предложи десерт к напитку без скидки. Через неделю сравни средний чек и валовую прибыль на чек.')
        if now[1] >= old[1] and avg(now) >= avg(old):
            result.append('Число чеков и средний чек не снизились. Проверь запас лидеров продаж перед пиком и сравни время ожидания через неделю.')
    return '\n'.join(result)


def analytics(command, end, org, token):
    if command == '/tips':
        return advice(end, org, token)
    if command == '/compare':
        lines = ['Выручка · чеки · средний чек']
        for month in (False, True):
            lines += [''] + compare_period(end, month, org, token)
        return '\n'.join(lines)
    return breakdown(end, org, token, command == '/hours')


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
    try:
        message = period_report(date, date, cfg[keys[3]], token)
    except (RuntimeError, ValueError, KeyError, InvalidOperation) as error:
        print('Extended report unavailable:', type(error).__name__, flush=True)
        message = report(date, sales(date, cfg[keys[3]], token),
                         sales(date - timedelta(days=1), cfg[keys[3]], token))
    try:
        message += '\n\n' + advice(date, cfg[keys[3]], token)
    except Exception as error:
        print('Advice unavailable:', type(error).__name__, flush=True)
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
