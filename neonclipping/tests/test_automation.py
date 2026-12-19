import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import automation


class Queue:
    def __init__(self): self.items = []
    def enqueue(self, kind, payload, when): self.items.append((kind, payload)); return {'id': 'x'}


class Automation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.data = Path(self.tmp.name) / 'data'; self.data.mkdir()
        self.watch = Path(self.tmp.name) / 'rec'; self.watch.mkdir(); self.q = Queue()
        automation._ctx.update(data=self.data, probe=lambda p: {'duration': 60}, queue=lambda: self.q, seen={}, status='off', last='')

    def tearDown(self): self.tmp.cleanup()

    def test_banned_words_whole_word_any_case(self):
        self.assertEqual(automation.lint(['Holy SHIT bro', 'classic'], ['shit', 'ass']), ['shit'])
        self.assertEqual(automation.lint(['a classy assistant'], ['ass']), [])

    def test_settings_validation(self):
        with self.assertRaises(ValueError): automation.save(self.data, {'webhook_url': 'http://evil.example.com/x'})
        with self.assertRaises(ValueError): automation.save(self.data, {'watch_folder': str(self.watch / 'nope')})
        with self.assertRaises(ValueError): automation.save(self.data, {'watch_on': True})
        cfg = automation.save(self.data, {'watch_folder': str(self.watch), 'watch_on': True, 'banned': 'a, b\nc', 'webhook_url': 'https://discord.com/api/webhooks/1/x'})
        self.assertEqual(cfg['banned'], ['a', 'b', 'c']); self.assertTrue(automation.read()['watch_on'])

    def test_watch_folder_takes_a_finished_file_once(self):
        automation.save(self.data, {'watch_folder': str(self.watch), 'watch_on': True, 'watch_count': 3})
        f = self.watch / 'stream.mp4'; f.write_bytes(b'0' * 300_000)
        old = time.time() - 120; os.utime(f, (old, old))
        automation._scan_once(); self.assertEqual(self.q.items, [])          # first sight: wait for a quiet poll
        automation._scan_once(); self.assertEqual(len(self.q.items), 1)      # size unchanged and old enough: taken
        automation._scan_once(); self.assertEqual(len(self.q.items), 1)      # never twice
        kind, payload = self.q.items[0]
        self.assertEqual((kind, payload['count'], payload['mode']), ('make', 3, 'fast'))
        self.assertTrue((self.data / (payload['id'] + '.mp4')).exists())

    def test_growing_file_and_non_video_ignored(self):
        automation.save(self.data, {'watch_folder': str(self.watch), 'watch_on': True})
        f = self.watch / 'live.mkv'; f.write_bytes(b'0' * 300_000)
        automation._scan_once(); f.write_bytes(b'0' * 400_000); automation._scan_once()
        self.assertEqual(self.q.items, [])
        (self.watch / 'notes.txt').write_text('x'); automation._scan_once(); self.assertEqual(self.q.items, [])

    def test_webhook_sends_small_json_only(self):
        automation.save(self.data, {'webhook_url': 'https://example.com/hook'})
        sent = []
        class R:
            def read(self, n): return b''
        with mock.patch('urllib.request.urlopen', side_effect=lambda req, timeout=0: sent.append(json.loads(req.data)) or R()):
            automation.notify(self.data, {'title': 'T', 'hook': 'H', 'score': 70, 'file': 'abc', 'secret': 'no'})
            time.sleep(.3)
        self.assertEqual(sent[0]['title'], 'T'); self.assertNotIn('secret', sent[0])

    def test_youtube_autopost_settings_validation(self):
        with self.assertRaises(ValueError): automation.save(self.data, {'yt_privacy': 'friends'})
        with self.assertRaises(ValueError): automation.save(self.data, {'yt_gap_minutes': 2000})
        with self.assertRaises(ValueError): automation.save(self.data, {'yt_daily_cap': 30})
        with self.assertRaises(ValueError): automation.save(self.data, {'yt_min_score': 150})
        cfg = automation.save(self.data, {'yt_auto_on': True, 'yt_privacy': 'unlisted', 'yt_gap_minutes': 30, 'yt_daily_cap': 5, 'yt_min_score': 65, 'yt_skip_flagged': False})
        self.assertTrue(cfg['yt_auto_on'])
        self.assertEqual((cfg['yt_privacy'], cfg['yt_gap_minutes'], cfg['yt_daily_cap'], cfg['yt_min_score']), ('unlisted', 30, 5, 65))
        self.assertFalse(cfg['yt_skip_flagged'])

    def test_youtube_autopost_skips_flagged_and_low_score(self):
        automation.save(self.data, {'yt_auto_on': True, 'yt_min_score': 70, 'yt_skip_flagged': True})
        with mock.patch('social.auto_queue_youtube') as mocked:
            automation.notify(self.data, {'title': 'Bad', 'score': 90, 'file': 'c1', 'flags': ['banned']})
            self.assertEqual(automation._ctx['yt_last'], 'skipped (flagged)')
            automation.notify(self.data, {'title': 'Meh', 'score': 50, 'file': 'c2', 'flags': []})
            self.assertEqual(automation._ctx['yt_last'], 'skipped (low score)')
            time.sleep(.1)
            mocked.assert_not_called()

    def test_youtube_autopost_queues_and_deduplicates(self):
        import contextlib, social, sqlite3, threading
        clip_id = 'a' * 32
        (self.data / f'{clip_id}.mp4').write_bytes(b'0' * 100)
        with contextlib.closing(sqlite3.connect(self.data / 'jobs.sqlite3')) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, payload TEXT, status TEXT, created REAL, updated REAL, not_before REAL, error TEXT, result TEXT, attempts INTEGER)')
        wake = threading.Event()
        app = type('App', (), {'processing_queue': type('PQ', (), {'wake': wake})()})()
        automation._ctx['app'] = app
        automation.save(self.data, {'yt_auto_on': True, 'yt_privacy': 'unlisted', 'yt_gap_minutes': 45, 'yt_daily_cap': 2})
        acct = {'id': 'UC123', 'name': 'Test Channel', 'privacy': ('private', 'unlisted', 'public')}
        with mock.patch('social.account', return_value=acct):
            automation.notify(self.data, {'title': 'Great Clip', 'score': 88, 'file': clip_id, 'flags': []})
            self.assertTrue(wake.wait(timeout=2.0), automation._ctx['yt_last'])
            dup = social.auto_queue_youtube(app, self.data, {'title': 'Great Clip', 'score': 88, 'file': clip_id}, automation.read(self.data))
        self.assertTrue(dup.get('duplicate'))
        with contextlib.closing(sqlite3.connect(self.data / 'jobs.sqlite3')) as db:
            posts = db.execute('SELECT status, payload FROM posts').fetchall()
            jobs = db.execute("SELECT kind, status FROM jobs WHERE kind='social'").fetchall()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][0], 'waiting')
        payload = json.loads(posts[0][1])
        self.assertEqual(payload['privacy'], 'unlisted')
        self.assertIn('#Shorts', payload['description'])
        self.assertIn('Shorts', payload['hashtags'])
        self.assertEqual(jobs, [('social', 'queued')])

    def test_youtube_metadata_from_srt_and_publish_snippet(self):
        import social
        clip_id = 'b' * 32
        (self.data / f'{clip_id}.mp4').write_bytes(b'0' * 100)
        (self.data / f'{clip_id}.srt').write_text('1\n00:00:00,000 --> 00:00:03,000\nInsane clutch at the final circle!\n', encoding='utf-8')
        meta = social.build_youtube_metadata({'file': clip_id, 'title': 'Dialogue candidate', 'hashtags': ['gaming', 'clutch']}, self.data)
        self.assertEqual(meta['title'], 'Insane clutch at the final circle')
        self.assertIn('#gaming #clutch #Shorts', meta['description'])
        self.assertEqual(meta['hashtags'], ['gaming', 'clutch', 'Shorts'])
        calls = []
        class Resp:
            headers = {'Location': 'https://www.googleapis.com/upload/youtube/v3/videos?upload_id=1'}
            def json(self): return {'id': 'yt123'}
        def fake_call(method, url, platform=None, **kwargs):
            calls.append((method, url, kwargs))
            return Resp()
        acct = {'id': 'UC123', 'name': 'Test Channel', 'privacy': ('private', 'unlisted', 'public')}
        row = {'platform': 'youtube', 'account': 'UC123', 'privacy': 'private', 'clip': clip_id, **meta}
        with mock.patch('social.account', return_value=acct), mock.patch('social.call', side_effect=fake_call):
            vid = social.publish(row, self.data)
        self.assertEqual(vid, 'yt123')
        snippet = calls[0][2]['json']['snippet']
        self.assertEqual(snippet['title'], meta['title'])
        self.assertEqual(snippet['description'], meta['description'])
        self.assertEqual(snippet['tags'], ['gaming', 'clutch', 'Shorts'])

    def test_run_now_triggers_scan_and_wakes_queue(self):
        import threading
        wake = threading.Event()
        self.q.wake = wake
        automation.save(self.data, {'watch_folder': str(self.watch), 'watch_on': False})
        f = self.watch / 'instant.mp4'; f.write_bytes(b'0' * 300_000)
        res = automation.run_now(self.data)
        self.assertTrue(res['ok'])
        self.assertEqual(res['imported'], 1)
        self.assertEqual(len(self.q.items), 1)
        self.assertTrue(wake.is_set())

    def test_youtube_credentials_saved_and_loaded(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import social_accounts
        app = FastAPI()
        social_accounts.attach(app, self.data)
        client = TestClient(app, base_url='http://127.0.0.1:8770')
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.dict(sys.modules, {'keyring': None}):
            for k in ('NEONCLIPPING_YOUTUBE_CLIENT_ID', 'NEONCLIPPING_YOUTUBE_CLIENT_SECRET', 'NEONCLIPPING_YOUTUBE_REDIRECT_URI'):
                os.environ.pop(k, None)
            r = client.post('/social/credentials/youtube', json={'client_id': 'cid-123', 'client_secret': 'sec-456', 'redirect_uri': 'http://127.0.0.1:8770/social-callback'})
            self.assertEqual(r.status_code, 200)
            g = client.get('/social/credentials/youtube').json()
            self.assertTrue(g['configured'])
            self.assertEqual(g['client_id'], 'cid-123')
            self.assertTrue(g['has_secret'])
            self.assertNotIn('client_secret', g)
            self.assertEqual(social_accounts.config('youtube'), ('cid-123', 'sec-456', 'http://127.0.0.1:8770/social-callback'))

    def test_multi_platform_auto_queue_and_stagger(self):
        import contextlib, social, sqlite3, threading
        clip_id = 'c' * 32
        (self.data / f'{clip_id}.mp4').write_bytes(b'0' * 100)
        with contextlib.closing(sqlite3.connect(self.data / 'jobs.sqlite3')) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, payload TEXT, status TEXT, created REAL, updated REAL, not_before REAL, error TEXT, result TEXT, attempts INTEGER)')
        wake = threading.Event()
        app = type('App', (), {'processing_queue': type('PQ', (), {'wake': wake})()})()
        cfg = automation.save(self.data, {'auto_platforms': ['youtube', 'tiktok', 'linkedin', 'twitter'], 'auto_stagger_minutes': 10, 'yt_gap_minutes': 0})
        accts = {
            'youtube': {'id': 'UC1', 'name': 'YT', 'privacy': ('private', 'unlisted', 'public')},
            'tiktok': {'id': 'tt1', 'name': 'TT', 'privacy': ('SELF_ONLY',), 'max_duration': 60},
            'linkedin': {'id': 'li1', 'name': 'LI', 'privacy': ('PUBLIC', 'CONNECTIONS')},
            'twitter': {'id': 'tw1', 'name': '@TW', 'privacy': ('public',)},
        }
        with mock.patch('social.account', side_effect=lambda p: accts[p]):
            res = social.auto_queue_platforms(app, self.data, {'file': clip_id, 'title': 'Multi Clip', 'score': 90}, cfg)
        self.assertEqual(len(res['queued']), 4)
        self.assertEqual(res['errors'], {})
        self.assertTrue(wake.is_set())
        times = [q['scheduled_at'] for q in res['queued']]
        self.assertGreaterEqual(times[1] - times[0], 590)
        self.assertGreaterEqual(times[2] - times[1], 590)
        self.assertGreaterEqual(times[3] - times[2], 590)

    def test_one_click_youtube_upload_and_skip_toggle(self):
        import contextlib, social, sqlite3, threading
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        clip_id = 'd' * 32
        (self.data / f'{clip_id}.mp4').write_bytes(b'0' * 100)
        with contextlib.closing(sqlite3.connect(self.data / 'jobs.sqlite3')) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, payload TEXT, status TEXT, created REAL, updated REAL, not_before REAL, error TEXT, result TEXT, attempts INTEGER)')
        wake = threading.Event()
        app = FastAPI()
        app.processing_queue = type('PQ', (), {'wake': wake})()
        social.attach(app, self.data, {}, lambda p: {'duration': 15})
        client = TestClient(app, base_url='http://127.0.0.1:8770')
        acct = {'id': 'UC1', 'name': 'YT', 'privacy': ('private', 'unlisted', 'public')}
        with mock.patch('social.account', return_value=acct):
            up = client.post('/social/youtube/toggle', json={'clip': clip_id, 'action': 'upload', 'title': 'One Click Clip'})
            self.assertEqual(up.status_code, 200)
            self.assertEqual(up.json()['status'], 'queued')
            self.assertTrue(wake.is_set())
            sk = client.post('/social/youtube/toggle', json={'clip': clip_id, 'action': 'skip'})
            self.assertEqual(sk.status_code, 200)
            self.assertEqual(sk.json()['status'], 'skipped')
        with contextlib.closing(sqlite3.connect(self.data / 'jobs.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT status FROM posts').fetchone()[0], 'skipped')
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE kind='social'").fetchone()[0], 'canceled')


if __name__ == '__main__':
    unittest.main()
