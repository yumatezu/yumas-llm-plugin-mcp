import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

import host_update as host
import update_queue as q

SHA = 'a' * 40


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        host.tick(self.directory)

    def test_queue_cancel_and_duplicate(self):
        d = self.directory
        self.assertTrue(q.status(d, 0)['updater_recent'])
        self.assertRaises(ValueError, q.enqueue, d, 'main', 0)
        first = q.enqueue(d, SHA, 0)
        self.assertEqual(first, q.enqueue(d, SHA, 0))
        self.assertRaises(ValueError, q.enqueue, d, 'b'*40, 0)
        self.assertEqual(q.cancel(d, 0)['state'], 'no_pending_request')

    def test_job_draining_and_exclusive_claim(self):
        d = self.directory
        with q.lease(d) as fd:
            active = os.dup(fd)
        try:
            self.assertEqual(q.enqueue(d, SHA, 1)['state'], 'waiting_for_jobs')
            with patch.object(host,'deploy') as deploy:
                host.tick(d)
                deploy.assert_not_called()
        finally:
            os.close(active)
        def run(sha, report):
            self.assertEqual(sha,SHA)
            report('building')
            self.assertEqual(q.status(d, 0)['state'], 'building')
            self.assertRaises(BlockingIOError, q.cancel, d, 0)
            self.assertRaises(BlockingIOError, q.enqueue, d, SHA, 0)
            return 'deployed'
        with patch.object(host,'deploy',side_effect=run) as deploy:
            host.tick(d)
            host.tick(d)
            self.assertEqual(deploy.call_count, 1)
        self.assertEqual(q.status(d,0)['last_update']['state'],'deployed')

    def test_failed_request_releases_queue(self):
        d = self.directory
        q.enqueue(d, SHA, 0)
        with patch.object(host, 'deploy',side_effect=RuntimeError()):
            self.assertRaises(RuntimeError, host.tick, d)
        self.assertFalse((d / q.REQUEST).exists())
        self.assertEqual(q.status(d,0)['last_update']['state'],'failed')

    def test_restart_does_not_repeat_unfinished_deployment(self):
        d = self.directory
        record = q.enqueue(d, SHA, 0)['request']
        q.write(d / q.STATUS, dict(record, state='restarting'))
        with patch.object(host, 'deploy') as deploy:
            host.tick(d)
            deploy.assert_not_called()
        self.assertEqual(q.status(d,0)['last_update']['state'], 'interrupted')

    def test_symlink_rejected(self):
        d = self.directory
        (d / q.REQUEST).symlink_to(d / q.HEARTBEAT)
        self.assertRaises(OSError, host.tick, d)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tip = SHA
        self.dirty = False
        self.services = 'research\nchatgpt\nhermes\nclaude'
        self.calls = []
        self.fail_build = False
        def command(*args, **kwargs):
            self.calls.append(args)
            if args[:2] == ('git','branch'): return 'main'
            if args[:2] == ('git','status'): return ' M server.py' if self.dirty else ''
            if args[:2] == ('git','rev-parse'): return self.tip
            if args[:2] == ('docker','inspect'): return 'sha256:'+'e'*64
            if args[-1] == '--services': return self.services
            if self.fail_build and 'build' in args: raise subprocess.CalledProcessError(1,args)
            return ''
        mocked = patch.object(host,'run',side_effect=command)
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_reject_newer_tip_or_dirty_checkout(self):
        self.tip = 'b'*40
        self.assertRaises(RuntimeError,host.deploy,SHA,Mock())
        self.tip = SHA
        self.dirty = True
        self.assertRaises(RuntimeError,host.deploy,SHA,Mock())
        self.assertFalse(any('merge' in c or 'up' in c for c in self.calls))

    def test_success(self):
        self.assertEqual(host.deploy(SHA,Mock()),'deployed')
        self.assertIn(('git','merge','--ff-only',SHA), self.calls)
        self.assertEqual(sum('up' in c for c in self.calls), 1)

    def test_requires_every_container(self):
        self.services = 'research'
        self.assertRaises(RuntimeError, host.deploy, SHA, Mock())
        self.assertFalse(any('up' in c for c in self.calls))
        with patch.object(host.time, 'sleep'):
            self.assertFalse(host.ready())
        self.services = 'claude\nhermes\nchatgpt\nresearch'
        self.assertTrue(host.ready())

    def test_build_failure_keeps_running_container(self):
        self.fail_build=True
        self.assertRaises(subprocess.CalledProcessError,host.deploy,SHA,Mock())
        self.assertFalse(any('up' in c for c in self.calls))

    def test_restore_previous_image(self):
        with patch.object(host,'ready',side_effect=[False, True]):
            self.assertEqual(host.deploy(SHA,Mock()),'rolled_back')
        self.assertEqual(sum('up' in c for c in self.calls), 2)
        self.assertIn(('docker','image','tag','sha256:'+'e'*64,host.IMAGE),self.calls)


class CheckoutTest(unittest.TestCase):
    def test_real_fetch_and_fast_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin = Path(tmp) / 'origin'
            repo = Path(tmp) / 'local'
            origin.mkdir()
            def git(*args, cwd=origin):
                return subprocess.check_output(['git', '-c', 'user.name=CI', '-c',
                    'user.email=ci@example.invalid', *args], cwd=cwd, text=True).strip()
            git('init', '-q', '-b', 'main')
            git('commit', '-qm', 'base', '--allow-empty')
            git('clone', '-q', str(origin), str(repo))
            state = repo / 'state'
            state.mkdir()
            (origin / 'change').write_text('new version')
            git('add','change')
            git('commit','-qm','next')
            sha = git('rev-parse','HEAD')
            q.enqueue(state,sha,0)
            real = host.run
            calls = []
            def command(*args, **kwargs):
                if args[0] == 'git':
                    return real(*args, **kwargs)
                self.assertEqual(args[0],'docker')
                calls.append(args)
                if args[1] == 'inspect': return 'sha256:'+'1'*64
                if args[-1] == '--services': return ' '.join(host.SERVICES)
                return ''
            with patch.object(host, 'ROOT', repo), patch.object(host, 'run', side_effect=command):
                host.tick(state)
            self.assertEqual(git('rev-parse','HEAD',cwd=repo),sha)
            self.assertEqual(q.status(state,0)['last_update']['state'],'deployed')
            self.assertTrue(any('exec' in cmd for cmd in calls))
