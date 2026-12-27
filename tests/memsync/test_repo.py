import os
import threading
import unittest

from tests.memsync.helpers import git
from tests.memsync.helpers import PairCase
from tests.memsync.helpers import write

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
from memsync import notes
from memsync import repo
from memsync import state

KEY = '-----BEGIN RSA PRIVATE KEY-----\n'  # pragma: allowlist secret


class SyncTest(PairCase):

    def test_new_memory_travels_to_the_other_clone(self) -> None:
        write(self.a, 'memory/fact.md', '---\nname: fact\ndescription: d\n---\nbody\n')
        r = repo.sync(self.a)
        self.assertTrue(r.ok and r.pushed, r.error)
        r = repo.sync(self.b)
        self.assertTrue(r.ok and r.pulled, r.error)
        self.assertEqual((self.b.memory / 'fact.md').read_text().splitlines()[-1], 'body')

    def test_index_lines_from_both_sides_survive(self) -> None:
        for ctx, name in ((self.a, 'one'), (self.b, 'two')):
            write(ctx, f'memory/{name}.md', 'x\n')
            with (ctx.memory / 'MEMORY.md').open('a') as f:
                f.write(f'- [{name}]({name}.md) — {name}\n')
        for ctx in (self.a, self.b, self.a):
            self.assertTrue(repo.sync(ctx).ok)
        for ctx in (self.a, self.b):
            text = (ctx.memory / 'MEMORY.md').read_text()
            self.assertIn('(one.md)', text)
            self.assertIn('(two.md)', text)

    def test_project_index_merges_like_the_main_one(self) -> None:
        rel = 'memory/index-albion.md'
        front = '<!-- paths: albion, albion_robot -->\n\n## albion\n'
        for name in ('one', 'two', 'three'):
            write(self.a, f'memory/{name}.md', 'x\n')
        write(self.a, rel, front + '- [one](one.md) — one\n')
        repo.sync(self.a)
        repo.sync(self.b)
        (self.a.memory / 'one.md').unlink()
        write(self.a, rel, front + '- [two](two.md) — two\n')
        write(self.b, rel, front + '- [one](one.md) — reworded\n- [three](three.md) — three\n')
        for ctx in (self.a, self.b, self.a):
            self.assertTrue(repo.sync(ctx).ok)
        for ctx in (self.a, self.b):
            text = (ctx.repo / rel).read_text()
            self.assertTrue(text.startswith(front), text)
            self.assertIn('(two.md)', text)
            self.assertIn('(three.md)', text)
            self.assertNotIn('(one.md)', text)
            self.assertEqual([p.name for p in ctx.memory.glob('*.conflict-*')], [])

    def test_project_index_keeps_paths_and_sections_of_both_sides(self) -> None:
        rel = 'memory/index-albion.md'
        text = '<!-- paths: {} -->\n\n## one\n- [a](a.md) — a\n{}\n## two\n- [b](b.md) — b\n'
        for name in 'abcd':
            write(self.a, f'memory/{name}.md', 'x\n')
        write(self.a, rel, text.format('albion', ''))
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, rel, text.format('albion, ws1', '- [c](c.md) — c\n'))
        write(self.b, rel, text.format('albion, ws2', '- [d](d.md) — d\n'))
        for ctx in (self.a, self.b, self.a):
            self.assertTrue(repo.sync(ctx).ok)
        for ctx in (self.a, self.b):
            merged = (ctx.repo / rel).read_text()
            for name in 'cd':
                self.assertLess(merged.index(f'({name}.md)'), merged.index('## two'))
            for ws in ('albion', 'ws1', 'ws2'):
                self.assertIn('- [b](b.md) — b', notes.project_index(ctx, ctx.home / ws))
            self.assertEqual(list(ctx.memory.glob('*.conflict-*')), [])

    def test_blocked_index_is_not_committed_by_the_tidy(self) -> None:
        rel = 'memory/index-albion.md'
        write(self.a, rel, '## albion\n- [a](a.md) — a\n')
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.b, rel, f'## albion\n- [a](a.md) — a\n{KEY}\n\n\n')
        write(self.a, 'memory/other.md', 'x\n')
        repo.sync(self.a)
        self.assertIn(rel, repo.sync(self.b).blocked)
        write(self.b, rel, '## albion\n- [a](a.md) — a, fixed\n')
        self.assertTrue(repo.sync(self.b).ok)
        repo.sync(self.a)
        self.assertIn('fixed', (self.a.repo / rel).read_text())

    def test_index_line_for_a_deleted_file_does_not_come_back(self) -> None:
        write(self.a, 'memory/one.md', 'x\n')
        write(self.a, 'memory/two.md', 'x\n')
        write(self.a, 'memory/MEMORY.md', 'note\n\n## ~/a\n- [one](one.md) — one\n- [two](two.md) — two\n')
        repo.sync(self.a)
        repo.sync(self.b)
        (self.a.memory / 'one.md').unlink()
        write(self.a, 'memory/MEMORY.md', 'note\n\n## ~/a\n- [two](two.md) — two\n')
        # b rewrites the line that a removed, so the union merge keeps b's version of it
        write(self.b, 'memory/MEMORY.md', 'note\n\n## ~/a\n- [one](one.md) — one, reworded\n- [two](two.md) — two\n')
        for ctx in (self.a, self.b, self.a):
            self.assertTrue(repo.sync(ctx).ok)
        for ctx in (self.a, self.b):
            self.assertNotIn('(one.md)', (ctx.memory / 'MEMORY.md').read_text())
            self.assertIn('(two.md)', (ctx.memory / 'MEMORY.md').read_text())

    def test_index_line_ahead_of_its_file_is_kept(self) -> None:
        write(self.b, 'memory/other.md', 'x\n')
        repo.sync(self.b)
        with (self.a.memory / 'MEMORY.md').open('a') as f:
            f.write('- [soon](soon.md) — file not written yet\n')
        self.assertTrue(repo.sync(self.a).pulled)
        self.assertIn('(soon.md)', (self.a.memory / 'MEMORY.md').read_text())

    def test_secret_file_is_not_committed_or_pushed(self) -> None:
        write(self.a, 'memory/key.md', KEY)
        write(self.a, 'memory/ok.md', 'fine\n')
        r = repo.sync(self.a)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.blocked, {'memory/key.md': 'private-key'})
        self.assertEqual(state.load_global(self.a)['blocked'], {'memory/key.md': 'private-key'})
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'ok.md').exists())
        self.assertFalse((self.b.memory / 'key.md').exists())
        self.assertNotIn('key.md', git(self.origin, 'log', '--stat', '--format=', 'main').stdout)
        write(self.a, 'memory/key.md', 'removed\n')
        repo.sync(self.a)
        self.assertEqual(state.load_global(self.a)['blocked'], {})
        repo.sync(self.b)
        self.assertEqual((self.b.memory / 'key.md').read_text(), 'removed\n')

    def test_secret_added_to_a_tracked_file_keeps_the_old_version_upstream(self) -> None:
        write(self.a, 'memory/note.md', 'v1\n')
        repo.sync(self.a)
        write(self.a, 'memory/note.md', 'v1\n' + KEY)
        self.assertEqual(repo.sync(self.a).blocked, {'memory/note.md': 'private-key'})
        repo.sync(self.b)
        self.assertEqual((self.b.memory / 'note.md').read_text(), 'v1\n')
        self.assertEqual((self.a.memory / 'note.md').read_text(), 'v1\n' + KEY)

    def test_secret_in_a_file_that_is_not_utf8_is_blocked(self) -> None:
        (self.a.memory / 'x.bin').write_bytes(b'\xff\xfe' + KEY.encode())
        self.assertEqual(repo.sync(self.a).blocked, {'memory/x.bin': 'private-key'})

    def test_secret_committed_by_hand_is_not_pushed(self) -> None:
        write(self.a, 'memory/manual.md', KEY)
        git(self.a.repo, 'add', '-A')
        git(self.a.repo, 'commit', '-q', '-m', 'by hand')
        r = repo.sync(self.a)
        self.assertFalse(r.ok)
        self.assertIn('secret', r.error)
        self.assertNotIn('manual.md', git(self.origin, 'log', '--stat', '--format=', 'main').stdout)

    def test_secret_in_a_merge_commit_or_a_binary_is_not_pushed(self) -> None:
        write(self.b, 'memory/other.md', 'x\n')
        repo.sync(self.b)
        write(self.a, 'memory/mine.md', 'x\n')
        git(self.a.repo, 'add', '-A')
        git(self.a.repo, 'commit', '-q', '-m', 'local')
        git(self.a.repo, 'fetch', '-q', 'origin')
        git(self.a.repo, 'merge', '-q', '--no-commit', 'origin/main')
        (self.a.memory / 'blob.bin').write_bytes(b'\x00\x01' + KEY.encode() + b'\x00')
        git(self.a.repo, 'add', '-A')
        r = repo.sync(self.a)
        self.assertFalse(r.ok)
        self.assertIn('secret', r.error)
        self.assertNotIn('blob.bin', git(self.origin, 'log', '--stat', '--format=', 'main').stdout)

    def test_blocked_file_does_not_stop_the_merge_of_the_same_file(self) -> None:
        write(self.a, 'memory/note.md', 'v1\n')
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, 'memory/note.md', 'v1\n' + KEY)
        write(self.b, 'memory/note.md', 'v2\n')
        repo.sync(self.b)
        r = repo.sync(self.a)
        self.assertTrue(r.ok, r.error)
        self.assertEqual((self.a.memory / 'note.md').read_text(), 'v2\n')
        self.assertEqual((self.a.memory / 'note.conflict-laptop.md').read_text(), 'v1\n' + KEY)
        repo.sync(self.a)
        self.assertEqual(state.load_global(self.a)['blocked'], {'memory/note.conflict-laptop.md': 'private-key'})

    def test_offline_counts_failures_and_keeps_local_commits(self) -> None:
        gone = self.origin.with_name('gone.git')
        self.origin.rename(gone)
        write(self.a, 'memory/late.md', 'x\n')
        self.assertFalse(repo.sync(self.a).ok)
        self.assertFalse(repo.sync(self.a).ok)
        g = state.load_global(self.a)
        self.assertEqual(g['fail_count'], 2)
        self.assertTrue(g['last_error'])
        self.assertIn('sync failed (2)', (self.a.state / 'sync.log').read_text())
        gone.rename(self.origin)
        self.assertTrue(repo.sync(self.a).pushed)
        self.assertEqual(state.load_global(self.a)['fail_count'], 0)
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'late.md').exists())

    def test_left_over_merge_is_finished_first(self) -> None:
        write(self.a, 'memory/same.md', 'base\n')
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, 'memory/same.md', 'from laptop\n')
        repo.sync(self.a)
        write(self.b, 'memory/same.md', 'from desktop\n')
        git(self.b.repo, 'add', '-A')
        git(self.b.repo, 'commit', '-q', '-m', 'local')
        git(self.b.repo, 'fetch', '-q', 'origin')
        with self.assertRaises(Exception):
            git(self.b.repo, 'merge', 'origin/main')
        self.assertTrue((self.b.repo / '.git' / 'MERGE_HEAD').exists())
        write(self.b, 'memory/unrelated.md', 'written after the crash\n')
        r = repo.sync(self.b)
        self.assertTrue(r.ok, r.error)
        self.assertFalse((self.b.repo / '.git' / 'MERGE_HEAD').exists())
        self.assertEqual((self.b.memory / 'same.md').read_text(), 'from laptop\n')
        self.assertEqual((self.b.memory / 'same.conflict-desktop.md').read_text(), 'from desktop\n')
        self.assertEqual((self.b.memory / 'unrelated.md').read_text(), 'written after the crash\n')
        # the file with git's conflict markers is kept too: someone may have edited it since
        self.assertIn('<<<<<<<', (self.b.memory / 'same.conflict-desktop-2.md').read_text())

    def test_edit_made_after_a_crashed_merge_survives(self) -> None:
        write(self.a, 'memory/same.md', 'base\n')
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, 'memory/same.md', 'from laptop\n')
        repo.sync(self.a)
        write(self.b, 'memory/same.md', 'from desktop\n')
        git(self.b.repo, 'add', '-A')
        git(self.b.repo, 'commit', '-q', '-m', 'local')
        git(self.b.repo, 'fetch', '-q', 'origin')
        with self.assertRaises(Exception):
            git(self.b.repo, 'merge', 'origin/main')
        write(self.b, 'memory/same.md', 'rewritten after the crash\n')
        self.assertTrue(repo.sync(self.b).ok)
        texts = sorted(p.read_text() for p in self.b.memory.glob('same*'))
        self.assertEqual(texts, ['from desktop\n', 'from laptop\n', 'rewritten after the crash\n'])

    def test_index_changed_during_the_tidy_is_not_overwritten(self) -> None:
        write(self.a, 'memory/one.md', 'x\n')
        write(self.a, 'memory/MEMORY.md', 'note\n\n## ~/a\n- [one](one.md) — one\n')
        repo.sync(self.a)
        repo.sync(self.b)
        (self.a.memory / 'one.md').unlink()
        write(self.a, 'memory/MEMORY.md', 'note\n')
        write(self.b, 'memory/MEMORY.md', 'note\n\n## ~/a\n- [one](one.md) — one, reworded\n')
        repo.sync(self.a)
        real = repo.index.tidy_index

        def tidy_while_claude_writes(text: str, existing: set[str], base: str | None = None) -> str:
            with (self.b.memory / 'MEMORY.md').open('a') as f:
                f.write('- [late](late.md) — added by Claude meanwhile\n')
            import os
            os.utime(self.b.memory / 'MEMORY.md', ns=(1, 1))
            return real(text, existing, base)

        repo.index.tidy_index = tidy_while_claude_writes
        self.addCleanup(setattr, repo.index, 'tidy_index', real)
        self.assertTrue(repo.sync(self.b).ok)
        self.assertIn('(late.md)', (self.b.memory / 'MEMORY.md').read_text())

    def test_names_with_spaces_and_japanese(self) -> None:
        write(self.a, 'memory/メモ 1.md', 'x\n')
        repo.sync(self.a)
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'メモ 1.md').exists())
        (self.b.memory / 'メモ 1.md').rename(self.b.memory / 'メモ 2.md')
        repo.sync(self.b)
        repo.sync(self.a)
        self.assertEqual(sorted(p.name for p in self.a.memory.glob('メモ*')), ['メモ 2.md'])

    def test_unsent(self) -> None:
        self.assertFalse(repo.unsent(self.a))
        write(self.a, 'memory/n.md', 'x\n')
        self.assertTrue(repo.unsent(self.a))
        repo.sync(self.a)
        self.assertFalse(repo.unsent(self.a))

    def test_a_look_at_the_repo_does_not_lock_the_index(self) -> None:
        # git status rewrites the index when a file's time changed, and a
        # commit of a running sync that meets that lock fails.
        index = self.a.repo / '.git' / 'index'
        os.utime(self.a.memory / 'MEMORY.md', (1, 1))
        before = index.read_bytes()
        self.assertFalse(repo.unsent(self.a))
        self.assertEqual(index.read_bytes(), before)

    def test_two_syncs_at_once_do_not_break_the_repo(self) -> None:
        write(self.a, 'memory/n.md', 'x\n')
        results = []
        threads = [threading.Thread(target=lambda: results.append(repo.sync(self.a))) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(all(r.ok for r in results), [r.error for r in results])
        git(self.a.repo, 'fsck', '--no-progress')
        self.assertEqual(git(self.a.repo, 'log', '--format=%s', '--', 'memory/n.md').stdout.count('\n'), 1)
        self.assertFalse(repo.unsent(self.a))

    def test_first_sync_into_an_empty_remote(self) -> None:
        empty = self.tmp / 'empty.git'
        git(self.tmp, 'init', '-q', '--bare', '-b', 'main', str(empty))
        fresh = self.tmp / 'fresh'
        git(self.tmp, 'init', '-q', '-b', 'main', str(fresh))
        git(fresh, 'remote', 'add', 'origin', str(empty))
        ctx = type(self.a)(repo=fresh, state=self.tmp / 'fresh-state', host='new', home=self.tmp)
        write(ctx, 'memory/first.md', 'x\n')
        r = repo.sync(ctx)
        self.assertTrue(r.ok and r.pushed, r.error)
        self.assertIn('first.md', git(empty, 'log', '--stat', '--format=', 'main').stdout)

    def test_request_sync_waits_for_the_background_run(self) -> None:
        write(self.a, 'memory/bg.md', 'x\n')
        self.assertTrue(repo.request_sync(self.a, wait=15))
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'bg.md').exists())
        self.assertGreater(state.load_global(self.a)['pull_attempt'], 0)

    def test_ssh_is_shared_only_through_the_git_environment(self) -> None:
        command = repo.ssh_command(self.a)
        for option in ('ControlMaster=auto', 'ControlPersist=yes', 'ServerAliveInterval=30', 'BatchMode=yes'):
            self.assertIn(option, command)
        control = command.split('ControlPath=')[1].split()[0]
        self.assertTrue(control.endswith('/ai-memsync-%C'))
        self.assertLess(len(control) - 2 + 40 + 17, 108)


class ConflictTest(PairCase):

    def test_both_versions_survive_on_both_machines(self) -> None:
        write(self.a, 'memory/same.md', 'base\n')
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, 'memory/same.md', 'from laptop\n')
        write(self.b, 'memory/same.md', 'from desktop\n')
        repo.sync(self.a)
        r = repo.sync(self.b)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.conflicts, ['memory/same.conflict-desktop.md'])
        repo.sync(self.a)
        for ctx in (self.a, self.b):
            self.assertEqual((ctx.memory / 'same.md').read_text(), 'from laptop\n')
            self.assertEqual((ctx.memory / 'same.conflict-desktop.md').read_text(), 'from desktop\n')

    def test_edit_wins_over_delete(self) -> None:
        write(self.a, 'memory/gone.md', 'base\n')
        repo.sync(self.a)
        repo.sync(self.b)
        (self.a.memory / 'gone.md').unlink()
        write(self.b, 'memory/gone.md', 'edited\n')
        repo.sync(self.a)
        self.assertTrue(repo.sync(self.b).ok)
        repo.sync(self.a)
        for ctx in (self.a, self.b):
            self.assertEqual((ctx.memory / 'gone.md').read_text(), 'edited\n')
            self.assertEqual(list(ctx.memory.glob('*.conflict-*')), [])

    def test_both_added_the_same_name(self) -> None:
        write(self.a, 'handoff/p-x.md', 'laptop note\n')
        write(self.b, 'handoff/p-x.md', 'desktop note\n')
        repo.sync(self.a)
        self.assertEqual(repo.sync(self.b).conflicts, ['handoff/p-x.conflict-desktop.md'])
        self.assertEqual((self.b.handoff / 'p-x.md').read_text(), 'laptop note\n')

    def test_second_conflict_gets_a_numbered_name(self) -> None:
        self.assertEqual(repo.conflict_name(self.a, 'memory/a.md'), 'memory/a.conflict-laptop.md')
        write(self.a, 'memory/a.conflict-laptop.md', 'x\n')
        self.assertEqual(repo.conflict_name(self.a, 'memory/a.md'), 'memory/a.conflict-laptop-2.md')


if __name__ == '__main__':
    unittest.main()
