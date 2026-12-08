import unittest
import asyncio
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app import main, storage
from app.mentions import format_mentions, normalize_mentions

class MentionsTests(unittest.TestCase):
    def test_config_and_format(self):
        self.assertEqual(format_mentions(['@testuser1','U0123456789','@testuser1']), '@testuser1 <@U0123456789>')
        with self.assertRaises(ValueError):
            format_mentions(['<!channel>'])

    def test_display_name_is_kept_as_text_instead_of_rejected(self):
        """A display name cannot notify anyone, but rejecting it blocked saving."""
        self.assertEqual(normalize_mentions(['@Dzmitryi Karaliou']), ['@Dzmitryi Karaliou'])
        self.assertEqual(format_mentions(['@Dzmitryi Karaliou']), '@Dzmitryi Karaliou')

    def test_display_name_does_not_become_a_mention(self):
        """Passed through as text: Slack shows it but sends no notification."""
        self.assertNotIn('<@', format_mentions(['@Dzmitryi Karaliou']))

    def test_member_id_and_username_are_accepted(self):
        self.assertEqual(normalize_mentions(['U0123456789']), ['U0123456789'])
        self.assertEqual(normalize_mentions(['@ilyos']), ['@ilyos'])
        self.assertEqual(format_mentions(['@ilyos']), '@ilyos')
        self.assertEqual(format_mentions(['U0123456789']), '<@U0123456789>')

    def test_broadcast_groups_are_rejected(self):
        for value in ['@here', '@channel', '@everyone']:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_mentions([value])

    def test_send_overrides_and_empty_list(self):
        cases=[{'title':'first','text':'body'}, {'title':'second','text':'edited body','comment':'extra'}]
        for operation in ['deposit','payout']:
            for users in [[], ['@testuser2'], ['U0123456789']]:
                sender=AsyncMock(return_value={'ts':'1.1'})
                with patch.object(storage,'get_slack_token',return_value='test-only'), patch.object(main,'get_slack_route',return_value=('C_TEST',['U_MUST_NOT_RETURN'])), patch.object(main,'post_message',sender):
                    response=asyncio.run(main.slack_send_cases(main.SendCasesRequest(region='TR',cases=cases,operation=operation,mention_users=users)))
                self.assertEqual(response['sent'],2)
                calls=sender.call_args_list
                parents=[c.args[2] for c in calls if not c.kwargs.get('thread_ts')]
                self.assertEqual(len(parents),2)
                for parent in parents:
                    self.assertNotIn('U_MUST_NOT_RETURN',parent)
                    self.assertIn('выплаты' if operation=='payout' else 'депозита',parent)
                    self.assertTrue(parent.startswith(format_mentions(users)) if users else not parent.startswith("@"))
                self.assertEqual(len(calls),5)

    def test_individual_requests(self):
        sender = AsyncMock(return_value={'ts': '1.1'})
        cases = [{'title': 'Android Chrome', 'text': 'body', 'request_text': 'Custom first'}, {'title': 'Desktop Chrome', 'text': 'body', 'request_text': 'Custom second'}]
        with patch.object(storage, 'get_slack_token', return_value='test-only'), patch.object(main, 'get_slack_route', return_value=('C_TEST', [])), patch.object(main, 'post_message', sender):
            asyncio.run(main.slack_send_cases(main.SendCasesRequest(region='TR', cases=cases, mention_users=['@testuser1'])))
        parents = [c.args[2] for c in sender.call_args_list if not c.kwargs.get('thread_ts')]
        self.assertEqual(parents, ['@testuser1 Custom first', '@testuser1 Custom second'])

    def test_blank_request_still_names_the_case(self):
        # A case saved without its own request (an added case with an empty
        # field) must still ping with the standard line and the case name.
        sender = AsyncMock(return_value={'ts': '1.1'})
        cases = [{'title': 'Название кейса', 'text': 'body', 'request_text': ''},
                 {'title': 'Без поля', 'text': 'body'}]
        with patch.object(storage, 'get_slack_token', return_value='test-only'), patch.object(main, 'get_slack_route', return_value=('C_TEST', [])), patch.object(main, 'post_message', sender):
            asyncio.run(main.slack_send_cases(main.SendCasesRequest(region='TR', cases=cases, operation='payout', mention_users=['@testuser1'])))
        parents = [c.args[2] for c in sender.call_args_list if not c.kwargs.get('thread_ts')]
        self.assertEqual(parents, ['@testuser1 Просьба провести тест выплаты.\nНазвание кейса',
                                   '@testuser1 Просьба провести тест выплаты.\nБез поля'])

    def test_invalid_mentions_do_not_send(self):
        sender=AsyncMock()
        with patch.object(storage,'get_slack_token',return_value='test-only'), patch.object(main,'get_slack_route',return_value=('C_TEST',[])), patch.object(main,'post_message',sender):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(main.slack_send_cases(main.SendCasesRequest(region='TR',cases=[{'title':'test','text':'test'}],mention_users=['<!channel>'])))
        self.assertEqual(raised.exception.status_code,400)
        sender.assert_not_awaited()

if __name__=='__main__':
    unittest.main()
