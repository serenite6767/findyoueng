import sqlite3
import unittest
from unittest.mock import Mock

from bot import Bot, CANCEL, NEW, SKIP, SUPPORT, UNBIND
from telegram_api import APIError


class BotTest(unittest.TestCase):
    def setUp(self):
        self.api = Mock(return_value={'message_id': 52, 'status': 'administrator'})
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.bot = Bot(self.api, db, {'moderation_chat': -1, 'channel': '@public'}, 'mybot')
        self.user = {'id': 12345, 'first_name': 'Пётр', 'username': 'secret'}

    def submit(self, named=False):
        msg = {'from': self.user, 'chat': {'id': 12345, 'type': 'private'}}
        self.bot.private(dict(msg, text=NEW))
        if named:
            self.bot.private(dict(msg, text=SKIP))
            self.bot.private(dict(msg, text='Привет'))
        else:
            self.bot.private(dict(msg, photo=[{'file_id': 'photo'}], caption='Ищу <b>'))
        data = ('named:' if named else 'anon:') + self.bot.drafts[12345]['key']
        self.bot.callback({'from': self.user, 'id': 'q', 'message': msg, 'data': data})

    def click(self, data):
        self.bot.callback({'from': {'id': 99}, 'id': 'q', 'data': data,
                           'message': {'chat': {'id': -1}, 'message_id': 52}})

    def sent(self, chat):
        return [c.kwargs for c in self.api.call_args_list if c.kwargs.get('chat_id') == chat
                and c.args[0].startswith('send')]

    def test_anonymous(self):
        self.submit()
        private = self.sent(-1)[0]['caption']
        for value in ('Пётр', '12345', '@secret', '№1'):
            self.assertIn(value, private)
        self.click('accept:1')
        self.click('accept:1')
        public, = self.sent('@public')
        for value in ('Пётр', '12345', '@secret', '№1'):
            self.assertNotIn(value, public['caption'])
        self.assertIn('Анонимно', public['caption'])
        self.assertIn('&lt;b&gt;', public['caption'])
        self.assertEqual(public['photo'], 'photo')

    def test_named_and_reject(self):
        self.submit(True)
        self.click('accept:1')
        self.assertIn('@secret', self.sent('@public')[0]['text'])
        self.submit()
        self.click('reject:2')
        self.assertEqual(self.sent(12345)[-1]['text'], 'Ваш пост №2 отклонен.')

    def test_permissions_and_ban(self):
        self.submit()
        self.submit(True)
        self.api.return_value['status'] = 'member'
        self.click('accept:1')
        self.assertFalse(self.sent('@public'))
        self.api.return_value['status'] = 'administrator'
        self.click('ban:2')
        self.assertTrue(self.bot.blocked(12345))
        self.assertEqual(self.bot.post(1)['status'], 'rejected')
        self.bot.handle({'message': {'chat': {'id': -1, 'type': 'group'}, 'from': {'id': 99}, 'text': '/unban 12345'}})
        self.assertFalse(self.bot.blocked(12345))

    def test_send_failure(self):
        self.submit()
        for error, status in [(APIError('denied'), 'pending'), (TimeoutError(), 'publishing')]:
            self.api.side_effect = [{'status': 'administrator'}, True, error, True]
            self.click('accept:1')
            self.assertEqual(self.bot.post(1)['status'], status)

    def test_start_and_support(self):
        msg = {'from': self.user, 'chat': {'id': 12345, 'type': 'private'}}
        self.bot.private(dict(msg, text='/start'))
        hello = self.sent(12345)[-1]
        self.assertIn('Как это работает', hello['text'])
        self.assertEqual(hello['reply_markup']['keyboard'][0], [NEW, SUPPORT])
        self.bot.private(dict(msg, text=SUPPORT))
        support = self.sent(12345)[-1]
        buttons = support['reply_markup']['inline_keyboard'][0]
        self.assertEqual([b['text'] for b in buttons], ['По боту', 'По постам'])
        for item, contact in zip(buttons, ['@serenitelifonova', '@Endonidia']):
            self.bot.callback({'from': self.user, 'id': 'q', 'message': msg, 'data': item['callback_data']})
            self.assertEqual(self.sent(12345)[-1]['text'], item['text'] + ': ' + contact)
        self.assertNotIn('звезды', self.bot.footer.lower())

    def test_setup_buttons(self):
        for uid in (12345, 8940835512, 1963931732):
            self.bot.private({'from': {'id': uid}, 'text': '/start'})
            messages = self.sent(uid)
            if uid == 12345:
                self.assertEqual(len(messages), 1)
                continue
            buttons = messages[-1]['reply_markup']['inline_keyboard'][0]
            self.assertIn('?startchannel', buttons[0]['url'])
            self.assertIn('?startgroup', buttons[1]['url'])
            self.assertEqual(len(messages[-1]['reply_markup']['inline_keyboard']), 2 if uid == 8940835512 else 1)

    def bind(self, kind, target, uid=8940835512, publish=True):
        info = {'type': 'channel' if kind == 1 else 'supergroup', 'id': target, 'title': 'Test', 'username': 'updated'}
        replies = {'getChat': info, 'getMe': {'id': 88},
                   'getChatMember': {'status': 'administrator', 'can_post_messages': publish}}
        self.api.side_effect = lambda method, **kw: replies.get(method, self.api.return_value)
        self.bot.handle({'message': {'from': {'id': uid}, 'chat': {'id': uid, 'type': 'private'},
                                     'chat_shared': {'request_id': kind, 'chat_id': target}}})
        self.api.side_effect = None

    def test_binding_access(self):
        for uid in (1963931732, 12345):
            self.bind(1, -5, uid)
            self.assertEqual(self.sent(uid)[-1]['text'], 'Нет доступа.')
        self.bind(1, -5, publish=False)
        self.assertEqual(self.bot.channel, '@public')
        self.submit()
        self.bind(2, -4)
        self.assertEqual(self.bot.group, -1)

    def test_binding_restart(self):
        uid = 8940835512
        self.bot.private({'from': {'id': uid}, 'chat': {'id': uid}, 'text': '/bind'})
        rows = self.sent(uid)[-1]['reply_markup']['keyboard']
        self.assertEqual([row[0]['request_chat']['chat_is_channel'] for row in rows[:2]], [True, False])
        self.bind(1, -5)
        self.bind(2, -4)
        self.bot = Bot(self.api, self.bot.db, {'moderation_chat': -1, 'channel': '@public'}, 'mybot')
        self.submit(True)
        self.assertEqual(len(self.sent(-4)), 1)
        self.bot.callback({'from': {'id': 99}, 'id': 'q', 'data': 'accept:1',
                           'message': {'chat': {'id': -4}, 'message_id': 52}})
        self.assertIn('t.me/updated', self.sent(-5)[0]['text'])

    def added(self, uid, chat, status, publish=True):
        member = {'status': status, 'can_post_messages': publish} if status == 'administrator' else {'status': status}
        self.bot.handle({'my_chat_member': {'from': {'id': uid}, 'chat': chat, 'new_chat_member': member}})

    def test_auto_binding(self):
        owner, channel = 8940835512, {'id': -5, 'type': 'channel', 'title': 'Канал', 'username': 'updated'}
        self.added(12345, channel, 'administrator')
        self.assertEqual(self.bot.channel, '@public')
        self.added(owner, channel, 'member')
        self.assertIn('администратором', self.sent(owner)[-1]['text'])
        self.added(owner, channel, 'administrator', publish=False)
        self.assertIn('публиковать', self.sent(owner)[-1]['text'])
        self.assertEqual(self.bot.channel, '@public')
        self.added(owner, channel, 'administrator')
        self.assertEqual(self.bot.channel, -5)
        self.assertIn('t.me/updated', self.bot.footer)
        self.added(owner, {'id': -4, 'type': 'supergroup', 'title': 'Группа'}, 'administrator')
        self.assertEqual(self.bot.group, -4)
        self.submit()
        self.assertEqual(len(self.sent(-4)), 1)
        self.added(owner, {'id': -4, 'type': 'supergroup', 'title': 'Группа'}, 'left')
        self.assertEqual(self.bot.group, -4)

    def test_not_configured(self):
        api = Mock(return_value={'message_id': 1})
        bot = Bot(api, self.bot.db, {}, 'mybot')
        for uid, hint in ((12345, 'поддержк'), (8940835512, '/bind')):
            bot.private({'from': {'id': uid}, 'chat': {'id': uid, 'type': 'private'}, 'text': NEW})
            text = api.call_args.kwargs['text']
            self.assertIn('Приём заявок пока не настроен.', text)
            self.assertIn(hint, text)

    def test_unbind(self):
        owner = 8940835512
        msg = lambda text, uid: {'from': {'id': uid}, 'chat': {'id': uid, 'type': 'private'}, 'text': text}
        self.submit()
        self.bot.private(msg(UNBIND[1], 12345))
        self.assertEqual(self.sent(12345)[-1]['text'], 'Нет доступа.')
        self.assertEqual(self.bot.channel, '@public')
        self.bot.private(msg(UNBIND[1], owner))
        self.assertIsNone(self.bot.channel)
        self.assertIn('Приём заявок остановлен.', self.sent(owner)[-2]['text'])
        rows = self.sent(owner)[-1]['reply_markup']['keyboard']
        self.assertEqual(rows[-2:], [[UNBIND[2]], [CANCEL]])
        self.bot.private(msg(UNBIND[2], owner))
        self.assertEqual(self.bot.group, -1)
        self.assertIn('завершите проверку', self.sent(owner)[-1]['text'])
        self.click('reject:1')
        self.bot.private(msg(UNBIND[2], owner))
        self.assertIsNone(self.bot.group)
        restarted = Bot(self.api, self.bot.db, {'moderation_chat': -1, 'channel': '@public'}, 'mybot')
        self.assertIsNone(restarted.channel)
        self.assertIsNone(restarted.group)
        restarted.private(msg(NEW, 12345))
        self.assertIn('Приём заявок пока не настроен.', self.sent(12345)[-1]['text'])
