"""Downloading the attachment of a marked reply.

The network is replaced by a fake fetcher: these tests pin the file layout, the
skip rules and the refusal to report success when nothing was saved.
"""
import json
import tempfile
import unittest
from pathlib import Path

from app.report import media


class DownloadTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old = media.MEDIA_DIR
        media.MEDIA_DIR = Path(self.tmp.name)
        self.addCleanup(lambda: setattr(media, 'MEDIA_DIR', self._old))

    def reply(self, *items):
        return {'attachments': json.dumps(list(items))}

    async def test_saves_file_under_channel_and_ts(self):
        calls = []

        async def fetch(url):
            calls.append(url)
            return b'\x89PNG\r\n'

        saved = await media.download(
            self.reply({'kind': 'image', 'name': 'shot 1.png', 'mimetype': 'image/png',
                        'u' 'rl_private': 'https://files.slack/x'}),
            fetch, channel='C04RH139B7F', ts='1796847935.205779',
        )
        self.assertEqual(calls, ['https://files.slack/x'])
        self.assertEqual(len(saved), 1)
        path = Path(saved[0]['path'])
        self.assertEqual(path.name, 'shot_1.png')
        self.assertEqual(path.parent.parent.name, 'C04RH139B7F')
        self.assertEqual(path.read_bytes(), b'\x89PNG\r\n')
        self.assertEqual(saved[0]['bytes'], 6)

    async def test_item_without_url_is_skipped(self):
        async def fetch(url):
            return b'data'

        saved = await media.download(
            self.reply({'kind': 'image', 'name': 'a.png'},
                       {'kind': 'video', 'name': 'b.mp4', 'url_private': 'https://f/b'}),
            fetch, channel='C', ts='1',
        )
        self.assertEqual([item['name'] for item in saved], ['b.mp4'])

    async def test_nothing_downloaded_is_an_error(self):
        async def fetch(url):
            return b''

        with self.assertRaises(media.MediaError):
            await media.download(
                self.reply({'kind': 'image', 'name': 'a.png', 'url_private': 'https://f/a'}),
                fetch, channel='C', ts='1',
            )

    async def test_no_attachments_is_an_error(self):
        async def fetch(url):
            return b'x'

        with self.assertRaises(media.MediaError):
            await media.download({'attachments': '[]'}, fetch, channel='C', ts='1')

    async def test_broken_attachments_json_is_ignored(self):
        async def fetch(url):
            return b'x'

        with self.assertRaises(media.MediaError):
            await media.download({'attachments': 'not json'}, fetch, channel='C', ts='1')

    async def test_name_without_extension_gets_one(self):
        async def fetch(url):
            return b'data'

        saved = await media.download(
            self.reply({'kind': 'video', 'name': 'clip', 'mimetype': 'video/mp4',
                        'url_private': 'https://f/v'}),
            fetch, channel='C', ts='2',
        )
        self.assertTrue(saved[0]['name'].endswith('.mp4'))


if __name__ == '__main__':
    unittest.main()
