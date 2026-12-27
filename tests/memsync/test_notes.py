import unittest

from tests.memsync.helpers import git
from tests.memsync.helpers import PairCase
from tests.memsync.helpers import TmpCase
from tests.memsync.helpers import write

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
from memsync import config
from memsync import handoff
from memsync import notes
from memsync import repo
from memsync import state
from memsync.config import Ctx

MEM = '---\nname: n\ndescription: 要点\nmetadata:\n  type: user\n---\nbody\n'
HO = ('---\nproject: albion\ntitle: ドア再試行\nstatus: open\nupdated: 2026-12-19 02:30 main\n'
      'paths:\n  - albion/src/door\n  - albion_robot/ros\n---\n\n## 2026-12-19 02:30 main\n意図\n')


class LocalCase(TmpCase):

    def setUp(self) -> None:
        super().setUp()
        self.ctx = Ctx(repo=self.tmp / 'home' / 'ai-memory',
                       state=self.tmp / 'state',
                       host='laptop',
                       home=self.tmp / 'home')
        self.ctx.memory.mkdir(parents=True)
        self.ctx.handoff.mkdir()
        self.ctx.state.mkdir()


class NotesTest(LocalCase):

    def test_frontmatter(self) -> None:
        meta, body = notes.parse_frontmatter(HO)
        self.assertEqual(meta['paths'], ['albion/src/door', 'albion_robot/ros'])
        self.assertEqual(meta['status'], 'open')
        self.assertTrue(body.lstrip().startswith('## 2026-12-19'))
        self.assertEqual(notes.parse_frontmatter(MEM)[0]['description'], '要点')
        self.assertNotIn('type', notes.parse_frontmatter(MEM)[0])
        self.assertEqual(notes.parse_frontmatter('no front matter\n'), ({}, 'no front matter\n'))
        self.assertEqual(notes.parse_frontmatter('---\nnever closed\n'), ({}, '---\nnever closed\n'))
        self.assertEqual(notes.parse_frontmatter('---\ntitle: "a: b"\n---\n')[0]['title'], 'a: b')
        self.assertEqual(notes.parse_frontmatter(''), ({}, ''))

    def test_changes_lists_new_and_changed_but_not_own(self) -> None:
        write(self.ctx, 'memory/a.md', MEM)
        write(self.ctx, 'handoff/albion-door.md', HO)
        mine = write(self.ctx, 'memory/mine.md', MEM).stat()
        lines, snap = notes.changes(self.ctx, {}, {'memory/mine.md': [mine.st_mtime_ns, mine.st_size]})
        self.assertEqual(lines, [
            '- メモリ 追加: memory/a.md — 要点',
            '- 引き継ぎ 追加: handoff/albion-door.md — ドア再試行（albion、2026-12-19 02:30 main）',
        ])
        self.assertIn('memory/mine.md', snap)
        self.assertEqual(notes.changes(self.ctx, snap, {})[0], [])
        write(self.ctx, 'memory/a.md', MEM + 'more\n')
        self.assertEqual(notes.changes(self.ctx, snap, {})[0], ['- メモリ 更新: memory/a.md — 要点'])

    def test_own_write_changed_again_by_someone_else_is_listed(self) -> None:
        mine = write(self.ctx, 'memory/mine.md', MEM).stat()
        own = {'memory/mine.md': [mine.st_mtime_ns, mine.st_size]}
        write(self.ctx, 'memory/mine.md', MEM + 'merged in from the other machine\n')
        self.assertEqual(notes.changes(self.ctx, {}, own)[0], ['- メモリ 追加: memory/mine.md — 要点'])

    def test_memory_without_description(self) -> None:
        write(self.ctx, 'memory/plain.md', 'no front matter\n')
        self.assertEqual(notes.changes(self.ctx, {}, {})[0], ['- メモリ 追加: memory/plain.md'])

    def test_conflict_copy_gets_its_own_line(self) -> None:
        write(self.ctx, 'memory/a.conflict-main.md', MEM)
        write(self.ctx, 'handoff/p-x.conflict-main-2.md', HO)
        lines, _ = notes.changes(self.ctx, {}, {})
        self.assertEqual(lines, [
            '- 衝突: memory/a.md と memory/a.conflict-main.md の 2 つの版がある。1 つにまとめ、別名の方を消す',
            '- 衝突: handoff/p-x.md と handoff/p-x.conflict-main-2.md の 2 つの版がある。1 つにまとめ、別名の方を消す',
        ])
        self.assertEqual(notes.handoff_list(self.ctx, self.ctx.home), [])

    def test_capped(self) -> None:
        lines = notes.capped([f'- {i}' for i in range(13)])
        self.assertEqual(lines[-1], '- ほか 3 件')
        self.assertEqual(len(lines), 11)
        self.assertEqual(notes.capped(['- a']), ['- a'])

    def test_index_and_done_are_not_in_the_snapshot(self) -> None:
        write(self.ctx, 'memory/MEMORY.md', 'x\n')
        write(self.ctx, 'memory/index-albion.md', 'x\n')
        write(self.ctx, 'handoff/done/old.md', HO)
        write(self.ctx, 'memory/notes.txt', 'x\n')
        self.assertEqual(notes.snapshot(self.ctx), {})

    def test_project_index_is_read_only_in_its_folders(self) -> None:
        for name, paths in (('albion', 'albion, albion_robot'), ('pochi', 'pochi')):
            write(self.ctx, f'memory/index-{name}.md',
                  f'<!-- paths: {paths} -->\n\n## {name}\n- [x]({name}-x.md) — x\n')
        write(self.ctx, 'memory/index-none.md', '## none\n- [x](none-x.md) — x\n')
        for cwd in ('albion/src/door', 'albion_robot'):
            out = '\n'.join(notes.project_index(self.ctx, self.ctx.home / cwd))
            self.assertIn('memory/index-albion.md', out)
            self.assertIn('(albion-x.md)', out)
            self.assertNotIn('paths:', out)
            self.assertNotIn('pochi', out)
            self.assertNotIn('none', out)
        for cwd in ('', 'dotfiles'):
            self.assertEqual(notes.project_index(self.ctx, self.ctx.home / cwd), [])

    def test_a_conflict_copy_of_an_index_shows_up(self) -> None:
        write(self.ctx, 'memory/index-albion.conflict-main.md', 'x\n')
        self.assertEqual(notes.conflict_copies(self.ctx), ['memory/index-albion.conflict-main.md'])

    def test_handoff_list_filters_by_cwd(self) -> None:
        write(self.ctx, 'handoff/albion-door.md', HO)
        write(self.ctx, 'handoff/pochi-cam.md', HO.replace('albion', 'pochi').replace('ドア再試行', 'カメラ'))
        here = notes.handoff_list(self.ctx, self.ctx.home / 'albion' / 'src' / 'door' / 'include')
        self.assertEqual(here, [
            notes.LIST_HEADER,
            '- albion-door.md — ドア再試行（albion、2026-12-19 02:30 main）',
            '- ほか 1 件（今の作業フォルダに合わないもの）',
        ])
        self.assertEqual(len(notes.handoff_list(self.ctx, self.ctx.home)), 3)
        self.assertEqual(notes.handoff_list(self.ctx, self.ctx.home / 'albion'), here)
        others = ['- ほか 2 件（今の作業フォルダに合わないもの）']
        self.assertEqual(notes.handoff_list(self.ctx, self.ctx.home / 'panda')[1:], others)

    def test_done_and_missing_handoffs_give_nothing(self) -> None:
        self.assertEqual(notes.handoff_list(self.ctx, self.ctx.home), [])
        write(self.ctx, 'handoff/x.md', HO.replace('status: open', 'status: done'))
        self.assertEqual(notes.handoff_list(self.ctx, self.ctx.home), [])

    def test_handoff_without_paths_matches_everywhere(self) -> None:
        write(self.ctx, 'handoff/x.md', '---\ntitle: t\n---\n')
        self.assertEqual(len(notes.handoff_list(self.ctx, self.ctx.home / 'anything')), 2)


class MachinePartTest(LocalCase):

    def setUp(self) -> None:
        super().setUp()
        self.work = self.ctx.home / 'proj'
        (self.work / 'src').mkdir(parents=True)
        git(self.tmp, 'init', '-q', '-b', 'main', str(self.work))
        (self.work / 'src' / 'a.py').write_text('print(1)\n')
        git(self.work, 'add', '-A')
        git(self.work, 'commit', '-q', '-m', 'feat: first')
        (self.work / 'src' / 'a.py').write_text('print(2)\n')
        write(self.ctx, 'handoff/x.md', HO)
        state.update_session(self.ctx, 's1', lambda s: s.update(handoff='handoff/x.md'))
        state.add_touched(self.ctx, 's1', str(self.work / 'src' / 'a.py'), 1.0)

    def test_machine_block_is_written_and_only_rewritten_on_change(self) -> None:
        self.assertTrue(handoff.write_machine_part(self.ctx, 's1', handoff.collect(self.ctx, 's1'), now=1000.0))
        text = (self.ctx.handoff / 'x.md').read_text()
        self.assertIn('<!-- machine:laptop:begin -->', text)
        self.assertIn('- `proj` ブランチ `main`、直近 `', text)
        self.assertIn('feat: first`、未コミット 1 件: `src/a.py`', text)
        self.assertIn('## 2026-12-19 02:30 main\n意図', text)
        self.assertTrue(text.startswith('---\nproject: albion\n'))
        self.assertEqual(notes.parse_frontmatter(text)[0]['paths'], ['albion/src/door', 'albion_robot/ros'])
        self.assertFalse(handoff.write_machine_part(self.ctx, 's1', handoff.collect(self.ctx, 's1'), now=2000.0))
        self.assertEqual((self.ctx.handoff / 'x.md').read_text(), text)
        git(self.work, 'commit', '-q', '-am', 'fix: second')
        self.assertTrue(handoff.write_machine_part(self.ctx, 's1', handoff.collect(self.ctx, 's1'), now=3000.0))
        text = (self.ctx.handoff / 'x.md').read_text()
        self.assertIn('fix: second`、未コミットなし', text)
        self.assertEqual(text.count('machine:laptop:begin'), 1)

    def test_sessions_of_one_host_share_the_block(self) -> None:
        self.assertTrue(handoff.write_machine_part(self.ctx, 's1', ['- `proj` ブランチ `main`、x'], now=1.0))
        state.update_session(self.ctx, 's2', lambda s: s.update(handoff='handoff/x.md'))
        self.assertTrue(handoff.write_machine_part(self.ctx, 's2', ['- `other` ブランチ `dev`、y'], now=2.0))
        self.assertTrue(handoff.write_machine_part(self.ctx, 's1', ['- `proj` ブランチ `fix`、z'], now=3.0))
        text = (self.ctx.handoff / 'x.md').read_text()
        self.assertIn('- `proj` ブランチ `fix`、z\n- `other` ブランチ `dev`、y\n', text)
        self.assertNotIn('`main`、x', text)
        self.assertFalse(handoff.write_machine_part(self.ctx, 's2', ['- `other` ブランチ `dev`、y'], now=4.0))

    def test_other_machines_block_is_kept(self) -> None:
        other = handoff.machine_block('desktop', '2026-12-19 01:00', ['- `proj` ブランチ `main`'])
        mine = handoff.machine_block('laptop', 't', ['- x'])
        text = handoff.replace_block(handoff.replace_block(HO, 'desktop', other), 'laptop', mine)
        self.assertIn(other, text)
        self.assertLess(text.index('machine:desktop:end'), text.index('machine:laptop:begin'))
        self.assertLess(text.index('machine:laptop:end'), text.index('## 2026-12-19 02:30 main'))
        again = handoff.replace_block(text, 'desktop', handoff.machine_block('desktop', 't2', ['- y']))
        self.assertIn(mine, again)
        self.assertNotIn(other, again)
        self.assertEqual(again.count(':begin -->'), 2)

    def test_block_goes_first_in_a_note_without_front_matter(self) -> None:
        text = handoff.replace_block('just text\n', 'laptop', handoff.machine_block('laptop', 't', ['- x']))
        self.assertTrue(text.startswith('<!-- machine:laptop:begin -->'))
        self.assertTrue(text.endswith('\n\njust text\n'))

    def test_no_handoff_or_done_handoff_is_skipped(self) -> None:
        self.assertIsNone(handoff.collect(self.ctx, 'none'))
        write(self.ctx, 'handoff/x.md', HO.replace('status: open', 'status: done'))
        self.assertIsNone(handoff.collect(self.ctx, 's1'))

    def test_files_outside_any_repo_and_inside_the_memory_repo_are_ignored(self) -> None:
        cache = {}
        self.assertIsNone(handoff.toplevel(self.ctx, str(self.ctx.home / 'loose.txt'), cache))
        self.assertEqual(cache, {str(self.ctx.home): ''})
        self.assertIsNone(handoff.toplevel(self.ctx, str(self.ctx.memory / 'a.md'), {}))
        self.assertIsNone(handoff.toplevel(self.ctx, str(self.ctx.home / 'no' / 'such' / 'f.py'), {}))
        self.assertEqual(handoff.toplevel(self.ctx, str(self.work / 'src' / 'a.py'), {}), str(self.work))

    def test_repo_that_does_not_answer_in_time_is_left_out(self) -> None:
        cap = config.REPO_GIT_CAP
        self.addCleanup(setattr, config, 'REPO_GIT_CAP', cap)
        config.REPO_GIT_CAP = 0.0
        self.assertEqual(handoff.collect(self.ctx, 's1'), [])
        self.assertFalse(handoff.write_machine_part(self.ctx, 's1', [], now=1.0))
        self.assertNotIn('machine:', (self.ctx.handoff / 'x.md').read_text())

    def test_note_edited_during_the_rewrite_is_left_alone(self) -> None:
        lines = handoff.collect(self.ctx, 's1')
        real = handoff.replace_block

        def edit_meanwhile(text: str, host: str, block: str) -> str:
            write(self.ctx, 'handoff/x.md', HO + 'Claude added this\n')
            import os
            os.utime(self.ctx.handoff / 'x.md', ns=(1, 1))
            return real(text, host, block)

        handoff.replace_block = edit_meanwhile
        self.addCleanup(setattr, handoff, 'replace_block', real)
        self.assertFalse(handoff.write_machine_part(self.ctx, 's1', lines, now=1.0))
        self.assertEqual((self.ctx.handoff / 'x.md').read_text(), HO + 'Claude added this\n')
        self.assertEqual([p.name for p in self.ctx.handoff.iterdir()], ['x.md'])


class DoneTest(PairCase):

    def test_done_handoff_moves_on_sync(self) -> None:
        write(self.a, 'handoff/x.md', HO)
        repo.sync(self.a)
        repo.sync(self.b)
        write(self.a, 'handoff/x.md', HO.replace('status: open', 'status: done'))
        repo.sync(self.a)
        repo.sync(self.b)
        for ctx in (self.a, self.b):
            self.assertFalse((ctx.handoff / 'x.md').exists())
            self.assertIn('status: done', (ctx.done / 'x.md').read_text())

    def test_done_name_taken_gets_a_number(self) -> None:
        write(self.a, 'handoff/done/x.md', 'old\n')
        write(self.a, 'handoff/x.md', HO.replace('status: open', 'status: done'))
        self.assertEqual(handoff.move_done(self.a), ['handoff/done/x-2.md'])
        self.assertEqual((self.a.done / 'x.md').read_text(), 'old\n')


if __name__ == '__main__':
    unittest.main()
