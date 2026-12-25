"""Private Coffee Club Telegram webhook. Scheduled reporting stays independent."""
import hmac
import json
import os
import time
from collections import deque
from datetime import datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from coffee_club_report import IIKO, api, period_report, analytics


def setting(key):
    value = os.environ[key].strip()
    if not value:
        raise RuntimeError('Missing ' + key)
    return value


BOT = setting('TELEGRAM_BOT_TOKEN')
OWNER = int(setting('TELEGRAM_CHAT_ID'))
ORG = setting('IIKO_ORG_ID')
MOSCOW = ZoneInfo('Europe/Moscow')
SECRET = hmac.digest(BOT.encode(), b'coffee-club-webhook-v1', 'sha256').hex()
BUTTONS = [['📊 Сегодня', '📈 Вчера'], ['📅 Неделя', '🗓 Месяц'], ['🏆 Топ-10 за месяц']]
BUTTONS += [['Часы', 'Каналы'], ['Сравнение', 'Рекомендации']]
EXTRA = {'часы': '/hours', 'каналы': '/channels', 'сравнение': '/compare', 'рекомендации': '/tips'}
MENU = ('Неделя — с понедельника, месяц — с первого числа по сегодня. Часы, каналы и рекомендации — за вчера. '
        'Сравнение — одинаковое число завершённых дней недели и месяца с предыдущими периодами. Утренний отчёт в 09:00 МСК.')
recent = deque(maxlen=256)
lock = Lock()


def telegram(method, **params):
    answer = api('https://api.telegram.org/bot' + BOT + '/' + method,
                 params, stage='Telegram ' + method)
    if not answer.get('ok'):
        raise RuntimeError('Telegram ' + method)
    return answer['result']


def answer(text):
    command = text.strip().lower().split('@', 1)[0].split(' ', 1)[0]
    last = datetime.now(MOSCOW).date()
    current = True
    top = False
    command = EXTRA.get(command, command)
    if command in EXTRA.values():
        last -= timedelta(days=1)
    elif command in ('/today', 'сегодня', '📊'):
        first = last
    elif command in ('/yesterday', '/report', 'вчера', '📈'):
        last -= timedelta(days=1)
        first = last
        current = False
    elif command in ('/week', 'неделя', '📅'):
        first = last - timedelta(days=last.weekday())
    elif command in ('/month', 'месяц', '🗓', '🗓️'):
        first = last.replace(day=1)
    elif command in ('/top', 'топ', 'топ-10', '🏆'):
        first = last.replace(day=1)
        top = True
    else:
        return MENU
    try:
        token = api(IIKO + '/api/v2/access_token', {
            'appId': setting('IIKO_APP_ID'),
            'clientSecret': setting('IIKO_CLIENT_SECRET'),
            'apiKey': setting('IIKO_API_KEY')}, stage='iiko auth')['token']
        if not token:
            raise ValueError()
        if command in EXTRA.values():
            return analytics(command, last, ORG, token)
        return period_report(first, last, ORG, token, current=current, top_only=top)
    except Exception as error:
        print('Report unavailable:', type(error).__name__, flush=True)
        return 'Не удалось получить данные iiko. Попробуй позже.'


def process(update):
    msg = update.get('message') or {}
    chat = msg.get('chat') or {}
    uid = update.get('update_id')
    if (chat.get('type') != 'private' or chat.get('id') != OWNER
            or (msg.get('from') or {}).get('id') != OWNER
            or not isinstance(uid, int) or not isinstance(msg.get('text'), str)
            or time.time() - msg.get('date', 0) > 600):
        return
    with lock:
        if uid in recent:
            return
        telegram('sendMessage', chat_id=OWNER, text=answer(msg['text']),
                 reply_markup={'keyboard': BUTTONS, 'resize_keyboard': True,
                               'is_persistent': True})
        recent.append(uid)
        print('Owner request delivered', flush=True)


def app(env, start_response):
    def respond(status):
        start_response(status, [('Content-Type', 'text/plain')])
        return [b'OK' if status == '200 OK' else b'']
    if env['REQUEST_METHOD'] in ('GET', 'HEAD') and env['PATH_INFO'] == '/':
        return respond('200 OK')
    if env['REQUEST_METHOD'] != 'POST' or env['PATH_INFO'] != '/telegram':
        return respond('404 Not Found')
    supplied = env.get('HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN', '')
    if not hmac.compare_digest(supplied.encode(), SECRET.encode()):
        return respond('403 Forbidden')
    try:
        size = int(env.get('CONTENT_LENGTH') or 0)
        if not 0 < size <= 1048576:
            return respond('400 Bad Request')
        data = json.loads(env['wsgi.input'].read(size))
        if not isinstance(data, dict):
            return respond('400 Bad Request')
    except ValueError:
        return respond('400 Bad Request')
    try:
        process(data)
    except Exception as error:
        print('Delivery failed:', type(error).__name__, flush=True)
        return respond('503 Service Unavailable')
    return respond('200 OK')


def configure():
    url = setting('RENDER_EXTERNAL_URL').rstrip('/') + '/telegram'
    if telegram('getMe')['username'].lower() != 'coffee_club_shali_ai_bot':
        raise RuntimeError('Unexpected bot')
    if telegram('getWebhookInfo')['url'] not in ('', url):
        raise RuntimeError('Another webhook already configured')
    telegram('setMyCommands', scope={'type': 'chat', 'chat_id': OWNER}, commands=[
        {'command': 'start', 'description': 'Открыть меню'},
        {'command': 'today', 'description': 'Сегодня на текущий момент'},
        {'command': 'yesterday', 'description': 'Отчёт за вчера'},
        {'command': 'week', 'description': 'С понедельника по сегодня'},
        {'command': 'month', 'description': 'С первого числа по сегодня'},
        {'command': 'top', 'description': 'Топ-10 за текущий месяц'},
        {'command': 'hours', 'description': 'Продажи по часам за вчера'},
        {'command': 'channels', 'description': 'Каналы продаж за вчера'},
        {'command': 'compare', 'description': 'Динамика за неделю и месяц'},
        {'command': 'tips', 'description': 'Рекомендации по итогам вчерашнего дня'}])
    telegram('setWebhook', url=url, secret_token=SECRET, max_connections=1,
             allowed_updates=['message'])
    print('Webhook configured', flush=True)


if __name__ == '__main__':
    configure()
    os.execlp('gunicorn', 'gunicorn', '-b', '0.0.0.0:' + os.getenv('PORT', '10000'),
              '--workers', '1', '--threads', '4', '--timeout', '120', 'coffee_bot:app')
