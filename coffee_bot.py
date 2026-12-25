"""Private Coffee Club Telegram webhook. Scheduled reporting stays independent."""
import hmac
import json
import os
import time
from collections import deque
from datetime import datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from coffee_club_report import IIKO, api, report, sales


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
BUTTONS = [['📊 Сегодня', '📈 Вчера']]
MENU = 'Выбери день для отчёта Coffee Club. Время московское. Утренний отчёт приходит в 09:00.'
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
    if command in ('/today', 'сегодня', '📊'):
        delta = 0
    elif command in ('/yesterday', '/report', 'вчера', '📈'):
        delta = 1
    else:
        return MENU
    now = datetime.now(MOSCOW)
    day = now.date() - timedelta(days=delta)
    try:
        token = api(IIKO + '/api/v2/access_token', {
            'appId': setting('IIKO_APP_ID'),
            'clientSecret': setting('IIKO_CLIENT_SECRET'),
            'apiKey': setting('IIKO_API_KEY')}, stage='iiko auth')['token']
        if not token:
            raise ValueError()
        current = sales(day, ORG, token)
        prior = sales(day - timedelta(days=1), ORG, token) if delta else None
        result = report(day, current, prior)
        if not delta:
            result = result.removesuffix('\nНет подтверждённых данных за предыдущий день.')
            result += now.strftime('\nПромежуточный отчёт на %H:%M МСК')
        return result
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
        {'command': 'yesterday', 'description': 'Отчёт за вчера'}])
    telegram('setWebhook', url=url, secret_token=SECRET, max_connections=1,
             allowed_updates=['message'])
    print('Webhook configured', flush=True)


if __name__ == '__main__':
    configure()
    os.execlp('gunicorn', 'gunicorn', '-b', '0.0.0.0:' + os.getenv('PORT', '10000'),
              '--workers', '1', '--threads', '4', '--timeout', '120', 'coffee_bot:app')
