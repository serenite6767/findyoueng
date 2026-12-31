import logging
import os
import secrets
import sqlite3
import time
import tomllib
from html import escape
from pathlib import Path

from telegram_api import APIError, Telegram

ROOT = Path(__file__).resolve().parent
NEW, SUPPORT = '👉 Отправить пост', '💬 Поддержка'
SKIP, CANCEL = 'Без фото', 'Отмена'
MENU = {'keyboard': [[NEW, SUPPORT]], 'resize_keyboard': True}
CONTACTS = {'По боту': '@serenitelifonova', 'По постам': '@Endonidia'}
OWNER = 8940835512
SETUP_USERS = {OWNER, 1963931732}
TARGETS = {1: '📢 Канал публикаций', 2: '👥 Группа модерации'}
UNBIND = {1: '🔓 Отвязать канал', 2: '🔓 Отвязать группу'}
UNBOUND = {1: '🔓 Канал публикаций отвязан.', 2: '🔓 Группа модерации отвязана.'}
HELLO = ('Привет! 👋 Это «Ищу тебя Энгельс» — бот, который помогает найти человека, '
         'с которым вы познакомились, но не успели обменяться контактами.\n\n'
         '<b>Как это работает:</b>\n'
         '1️⃣ Нажмите «👉 Отправить пост».\n'
         '2️⃣ Пришлите фото или нажмите «Без фото».\n'
         '3️⃣ Напишите описание встречи.\n'
         '4️⃣ Выберите: анонимно или ваш @username.\n'
         '5️⃣ Пост проверят модераторы и опубликуют в канале.')


def button(label, data):
    return {'text': label, 'callback_data': data}


def keyboard(*rows):
    return {'inline_keyboard': list(rows)}


class Bot:
    def __init__(self, api, db, config, username):
        self.api, self.db = api, db
        handle = str(config.get('channel'))
        self.defaults = {'group': config.get('moderation_chat'), 'channel': config.get('channel'),
                         'url': config.get('channel_url') or (f'https://t.me/{handle[1:]}' if handle.startswith('@') else '')}
        self.drafts = {}
        self.bot_url = f'https://t.me/{username}'
        db.row_factory = sqlite3.Row
        db.executescript('''
            CREATE TABLE IF NOT EXISTS bindings(kind INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, url TEXT);
            CREATE TABLE IF NOT EXISTS blocked(uid INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS posts(
                id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL,
                name TEXT, username TEXT, anonymous INTEGER, photo TEXT, body TEXT,
                status TEXT DEFAULT 'pending', review_id INTEGER);
        ''')
        self.load_bindings()

    def load_bindings(self):
        self.group, self.channel, self.channel_url = (
            self.defaults['group'], self.defaults['channel'], self.defaults['url'])
        for kind, chat_id, url in self.db.execute('SELECT kind, chat_id, url FROM bindings'):
            if kind == 1:
                self.channel = chat_id or None
                self.channel_url = url if chat_id else self.defaults['url']
            elif kind == 2:
                self.group = chat_id or None
        links = [('👉 Отправить пост', self.bot_url), ('🏆 Ищу тебя Энгельс', self.channel_url)]
        self.footer = '\n'.join(f'<a href="{escape(url)}">{label}</a>' for label, url in links if url)

    def binding_menu(self):
        rows = [[{'text': label, 'request_chat': {'request_id': kind, 'chat_is_channel': kind == 1,
                                                   'bot_is_member': True}}] for kind, label in TARGETS.items()]
        bound = {1: self.channel, 2: self.group}
        rows += [[UNBIND[kind]] for kind in TARGETS if bound[kind]]
        return self.send(OWNER, f'<b>🔗 Привязки</b>\nКанал: {escape(str(self.channel or "не задан"))}\n'
                         f'Группа: {self.group or "не задана"}\n\nДобавьте бота администратором, затем выберите '
                         'канал или закрытую группу. Выбор сразу заменит текущую привязку. '
                         'Кнопка «Отвязать» отключает чат до новой привязки. '
                         'В группе будут видны данные авторов.',
                         {'keyboard': rows + [[CANCEL]], 'resize_keyboard': True})

    def busy(self):
        return bool(self.db.execute(
            "SELECT 1 FROM posts WHERE status='publishing' OR (status='pending' AND review_id IS NOT NULL) LIMIT 1"
        ).fetchone())

    def save_binding(self, kind, target, url):
        if kind == 2 and target != self.group and self.busy():
            return False
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO bindings(kind, chat_id, url) VALUES(?,?,?)', (kind, target, url))
        self.load_bindings()
        return True

    def bind(self, shared):
        kind, target = shared.get('request_id'), shared.get('chat_id')
        if kind not in TARGETS or not target:
            return self.send(OWNER, 'Откройте /bind заново.')
        try:
            info = self.api('getChat', chat_id=target)
            types = ('channel',) if kind == 1 else ('group', 'supergroup')
            if info['type'] not in types or info['id'] != target:
                return self.send(OWNER, 'Неверный тип чата. Выберите другой.')
            bot = self.api('getChatMember', chat_id=target, user_id=self.api('getMe')['id'])
            owner = self.api('getChatMember', chat_id=target, user_id=OWNER)
        except (APIError, OSError) as exc:
            logging.warning('Проверка прав %s: %s', target, exc)
            return self.send(OWNER, 'Не удалось проверить права. Проверьте доступ бота и повторите /bind.')
        if owner['status'] not in ('administrator', 'creator') or bot['status'] != 'administrator':
            return self.send(OWNER, 'Вы и бот должны быть администраторами выбранного чата.')
        if kind == 1 and not bot.get('can_post_messages'):
            return self.send(OWNER, 'Дайте боту право публиковать сообщения в канале.')
        url = 'https://t.me/' + info['username'] if kind == 1 and info.get('username') else ''
        if not self.save_binding(kind, target, url):
            return self.send(OWNER, 'Сначала завершите проверку заявок в текущей группе. Привязка не изменена.')
        return self.send(OWNER, f'✅ {TARGETS[kind]}: {escape(info["title"])} (<code>{target}</code>).\n'
                         'Изменить другую привязку: /bind', MENU)

    def added(self, change):
        chat, status = change['chat'], change['new_chat_member']
        kind = 1 if chat['type'] == 'channel' else 2 if chat['type'] in ('group', 'supergroup') else 0
        if not kind or change['from']['id'] != OWNER:
            return
        title = escape(chat.get('title') or str(chat['id']))
        if status['status'] == 'member':
            return self.send(OWNER, f'Сделайте бота администратором «{title}», чтобы привязать чат.')
        if status['status'] != 'administrator':
            return
        if kind == 1 and not status.get('can_post_messages'):
            return self.send(OWNER, f'Дайте боту право публиковать сообщения в «{title}» и повторите.')
        url = 'https://t.me/' + chat['username'] if kind == 1 and chat.get('username') else ''
        if not self.save_binding(kind, chat['id'], url):
            return self.send(OWNER, 'Сначала завершите проверку заявок в текущей группе. Привязка не изменена.')
        self.send(OWNER, f'✅ {TARGETS[kind]}: {title} (<code>{chat["id"]}</code>).\n'
                         'Изменить привязку: /bind', MENU)

    def unbind(self, kind):
        if kind == 2 and self.busy():
            return self.send(OWNER, 'Сначала завершите проверку заявок в группе. Привязка не изменена.')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO bindings(kind, chat_id, url) VALUES(?,?,?)', (kind, 0, ''))
        self.load_bindings()
        note = ' Приём заявок остановлен.' if not self.group or not self.channel else ''
        self.send(OWNER, UNBOUND[kind] + note)
        return self.binding_menu()

    def send(self, chat, text, markup=None, photo=None):
        args = {'chat_id': chat, 'parse_mode': 'HTML'}
        if markup is not None:
            args['reply_markup'] = markup
        if photo:
            return self.api('sendPhoto', photo=photo, caption=text, **args)
        return self.api('sendMessage', text=text, link_preview_options={'is_disabled': True}, **args)

    def blocked(self, uid):
        return self.db.execute('SELECT 1 FROM blocked WHERE uid=?', (uid,)).fetchone()

    def post(self, number):
        return self.db.execute('SELECT * FROM posts WHERE id=?', (number,)).fetchone()

    def render(self, post, private=False):
        handle = '@' + post['username'] if post['username'] else 'нет username'
        author = 'Анонимно' if post['anonymous'] else handle
        text = f"🔍 <b>Поиск:</b> {escape(post['body'])}\n💬 <b>Автор:</b> {escape(author)}"
        if private:
            return (f"<b>Заявка №{post['id']}</b>\n{text}\n\n"
                    f"Отправитель: {escape(post['name'])} · {escape(handle)}\n"
                    f"ID: <code>{post['uid']}</code>")
        return text + '\n\n' + self.footer

    def private(self, msg):
        user = msg['from']
        uid = user['id']
        text = msg.get('text', '').strip()
        if text == '/bind' or 'chat_shared' in msg:
            if uid != OWNER or msg['chat']['id'] != OWNER:
                return self.send(uid, 'Нет доступа.')
            if 'chat_shared' in msg:
                return self.bind(msg['chat_shared'])
            return self.binding_menu()
        kind = next((kind for kind, label in UNBIND.items() if label == text), 0)
        if kind:
            if uid != OWNER:
                return self.send(uid, 'Нет доступа.')
            return self.unbind(kind)
        if self.blocked(uid):
            return self.send(uid, 'Вы заблокированы.')
        if text in (CANCEL, '/cancel') or text.split(' ')[0] == '/start':
            self.drafts.pop(uid, None)
            self.send(uid, HELLO, MENU)
            if uid in SETUP_USERS and text.split(' ')[0] == '/start':
                markup = keyboard(
                    [{'text': '📢 В канал', 'url': self.bot_url + '?startchannel&admin=post_messages'},
                     {'text': '👥 В группу', 'url': self.bot_url + '?startgroup&admin=manage_chat'}])
                if uid == OWNER:
                    markup['inline_keyboard'].append([button('🔗 Привязки', 'bind:menu')])
                return self.send(uid, '<b>Добавить бота</b>', markup)
            return
        if text == SUPPORT:
            return self.send(uid, '💬 <b>Поддержка</b>\nВыберите тему вопроса:',
                             keyboard([button(topic, 'support:' + topic) for topic in CONTACTS]))
        if text == NEW:
            if not self.group or not self.channel:
                hint = ('Откройте /bind и выберите канал и группу.' if uid == OWNER
                        else 'Напишите в поддержку: ' + CONTACTS['По боту'] + '.')
                return self.send(uid, 'Приём заявок пока не настроен. ' + hint)
            self.drafts[uid] = {'stage': 'photo'}
            return self.send(uid, 'Пришлите одно фото с согласия человека или нажмите «Без фото».',
                             {'keyboard': [[SKIP, CANCEL]], 'resize_keyboard': True})
        draft = self.drafts.get(uid)
        if not draft:
            return self.send(uid, 'Выберите действие.', MENU)
        if draft['stage'] == 'photo':
            if not msg.get('photo') and text != SKIP:
                return self.send(uid, 'Нужно фото или кнопка «Без фото».')
            draft.update(stage='body', photo=msg['photo'][-1]['file_id'] if msg.get('photo') else None)
            text = msg.get('caption', '').strip()
            if not text:
                return self.send(uid, 'Опишите человека на фото/видео.',
                                 {'keyboard': [[CANCEL]], 'resize_keyboard': True})
        if draft['stage'] == 'choice':
            return self.send(uid, 'Выберите подпись под предыдущим сообщением или нажмите «Отмена».')
        if not text or text == SKIP or len(text) > 600:
            return self.send(uid, 'Пришлите текст от 1 до 600 символов.')
        key = secrets.token_hex(6)
        draft.update(stage='choice', body=text, key=key)
        rows = [[button('Анонимно', 'anon:' + key)]]
        if user.get('username'):
            rows.append([button('@' + user['username'], 'named:' + key)])
        rows.append([button(CANCEL, 'cancel:' + key)])
        prompt = 'Как подписать пост?' if user.get('username') else 'Без @username доступна только анонимная публикация.'
        self.send(uid, prompt + '', keyboard(*rows))

    def answer(self, query, text):
        try:
            self.api('answerCallbackQuery', callback_query_id=query['id'], text=text)
        except APIError as exc:
            logging.warning('%s', exc)

    def submit(self, query, action, key):
        user = query['from']
        uid = user['id']
        draft = self.drafts.get(uid)
        if self.blocked(uid) or not draft or draft.get('key') != key:
            return self.answer(query, 'Заявка недоступна.')
        if action == 'cancel':
            self.drafts.pop(uid)
            self.answer(query, 'Отменено')
            return self.send(uid, 'Отправка отменена.', MENU)
        if action == 'named' and not user.get('username'):
            return self.answer(query, 'Установите username в настройках Telegram.')
        self.answer(query, 'Отправляю…')
        name = ' '.join(filter(None, [user['first_name'], user.get('last_name')]))
        with self.db:
            number = self.db.execute('''INSERT INTO posts(uid,name,username,anonymous,photo,body)
                VALUES(?,?,?,?,?,?)''', (uid, name, user.get('username'), action == 'anon',
                                         draft['photo'], draft['body'])).lastrowid
        post = self.post(number)
        controls = keyboard([button('✅ Принять пост', f'accept:{number}'),
                             button('❌ Отклонить пост', f'reject:{number}')],
                            [button('🚫 Заблокировать автора', f'ban:{number}')])
        try:
            review = self.send(self.group, self.render(post, True), controls, post['photo'])
        except Exception:
            with self.db:
                self.db.execute("UPDATE posts SET status='failed' WHERE id=?", (number,))
            self.send(uid, 'Не удалось передать заявку. Повторите выбор подписи позже.')
            raise
        with self.db:
            self.db.execute('UPDATE posts SET review_id=? WHERE id=?', (review['message_id'], number))
        self.drafts.pop(uid)
        self.send(uid, f'Ваш пост №{number} отправлен на проверку.', MENU)

    def admin(self, uid):
        return self.api('getChatMember', chat_id=self.group, user_id=uid)['status'] in ('creator', 'administrator')

    def finish(self, post, status, label):
        number = post['id']
        with self.db:
            self.db.execute('UPDATE posts SET status=? WHERE id=?', (status, number))
        text = self.render(post, True) + '\n\n<b>' + label + '</b>'
        args = dict(chat_id=self.group, message_id=post['review_id'], parse_mode='HTML',
                    reply_markup=keyboard())
        try:
            if post['photo']:
                self.api('editMessageCaption', caption=text, **args)
            else:
                self.api('editMessageText', text=text, **args)
        except Exception as exc:
            logging.warning('Не обновлена карточка №%s: %s', number, type(exc).__name__)
        try:
            self.send(post['uid'], f'Ваш пост №{number} ' + ('опубликован.' if status == 'published' else 'отклонен.'))
        except Exception as exc:
            logging.warning('Не доставлено уведомление №%s: %s', number, type(exc).__name__)

    def callback(self, query):
        chat = query['message']['chat']['id']
        uid = query['from']['id']
        action, _, key = query.get('data', '').partition(':')
        if action == 'bind':
            if chat != OWNER or uid != OWNER:
                return self.answer(query, 'Нет доступа.')
            self.answer(query, 'Привязки')
            return self.binding_menu()
        if chat == uid and action == 'support' and key in CONTACTS:
            if self.blocked(uid):
                return self.answer(query, 'Вы заблокированы.')
            self.answer(query, key)
            return self.send(uid, f'{key}: {CONTACTS[key]}')
        if chat == uid and action in ('anon', 'named', 'cancel'):
            return self.submit(query, action, key)
        if chat != self.group or not key.isdecimal() or not self.admin(uid):
            return self.answer(query, 'Только для администраторов группы.')
        post = self.post(int(key))
        if not post or post['review_id'] != query['message']['message_id']:
            return self.answer(query, 'Карточка недействительна.')
        if post['status'] == 'publishing':
            return self.answer(query, f'Проверьте канал! Если пост есть: /done {key}, иначе /retry {key}')
        if post['status'] != 'pending':
            return self.answer(query, 'Решение уже принято.')
        if action == 'ban':
            self.answer(query, 'Блокирую автора')
            author = post['uid']
            self.drafts.pop(author, None)
            with self.db:
                self.db.execute('INSERT OR IGNORE INTO blocked VALUES (?)', (author,))
            for item in self.db.execute("SELECT * FROM posts WHERE uid=? AND status='pending'", (author,)).fetchall():
                self.finish(item, 'rejected', '🚫 Отклонён, автор заблокирован')
        elif action == 'reject':
            self.answer(query, 'Отклоняю')
            self.finish(post, 'rejected', '❌ Отклонён')
        elif action == 'accept':
            if self.blocked(post['uid']):
                return self.answer(query, 'Автор заблокирован.')
            self.answer(query, 'Публикую…')
            self.status(key, 'publishing')
            try:
                self.send(self.channel, self.render(post), photo=post['photo'])
            except APIError as exc:
                self.status(key, 'pending')
                return self.send(chat, f'Пост №{key} не опубликован: {escape(str(exc))}. Повторите позже.')
            except Exception:
                return self.send(chat, f'Проверьте канал. Если №{key} опубликован: /done {key}, иначе /retry {key}')
            self.finish(post, 'published', '✅ Опубликован')

    def status(self, number, value):
        with self.db:
            self.db.execute('UPDATE posts SET status=? WHERE id=?', (value, number))

    def handle(self, update):
        if 'callback_query' in update:
            return self.callback(update['callback_query'])
        if 'my_chat_member' in update:
            return self.added(update['my_chat_member'])
        msg = update.get('message')
        if not msg:
            return
        chat = msg['chat']['id']
        if msg['chat']['type'] == 'private':
            return self.private(msg)
        parts = msg.get('text', '').split()
        if chat != self.group or len(parts) != 2 or not parts[1].isdecimal():
            return
        cmd, key = parts[0].split('@')[0], int(parts[1])
        if cmd not in ('/unban', '/done', '/retry') or not self.admin(msg['from']['id']):
            return
        if cmd == '/unban':
            with self.db:
                self.db.execute('DELETE FROM blocked WHERE uid=?', (key,))
            return self.send(chat, f'Пользователь {key} разблокирован.')
        post = self.post(key)
        if post and post['status'] == 'publishing':
            if cmd == '/done':
                self.finish(post, 'published', '✅ Опубликован')
            else:
                self.status(key, 'pending')
                self.send(chat, f'Пост №{key} снова доступен для проверки.')


def main():
    token = os.getenv('BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('Задайте переменную окружения BOT_TOKEN')
    path = ROOT / 'config.toml'
    config = tomllib.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    api = Telegram(token)
    bot = Bot(api, sqlite3.connect(ROOT / 'posts.sqlite3'), config, api('getMe')['username'])
    offset = 0
    print(f'Бот запущен · канал: {bot.channel} · группа: {bot.group}', flush=True)
    while True:
        try:
            updates = api('getUpdates', timeout=30, offset=offset,
                          allowed_updates=['message', 'callback_query', 'my_chat_member'])
            for update in updates:
                offset = update['update_id'] + 1
                bot.handle(update)
        except APIError as exc:
            logging.error('%s', exc)
            time.sleep(3)
        except Exception as exc:
            logging.error('Ошибка обработки: %s: %s', type(exc).__name__, exc)
            time.sleep(3)


if __name__ == '__main__':
    main()


