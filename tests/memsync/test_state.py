import unittest

from tests.memsync import helpers
from tests.memsync.helpers import TmpCase

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
from memsync import state
from memsync.config import Ctx


class StateTest(TmpCase):

    def setUp(self) -> None:
        super().setUp()
        self.ctx = Ctx(repo=self.tmp / 'repo', state=self.tmp / 'state', host='h', home=self.tmp)
        self.ctx.state.mkdir()

    def test_update_global_round_trip(self) -> None:
        state.update_global(self.ctx, lambda g: g.update(fail_count=2))
        self.assertEqual(state.load_global(self.ctx)['fail_count'], 2)

    def test_corrupt_state_is_empty(self) -> None:
        (self.ctx.state / 'global.json').write_text('{"fail_count": ')
        self.assertEqual(state.load_global(self.ctx), {})
        (self.ctx.state / 'sessions').mkdir(parents=True, exist_ok=True)
        (self.ctx.state / 'sessions' / 's1.json').write_text('')
        self.assertEqual(state.load_session(self.ctx, 's1'), {})
        state.update_session(self.ctx, 's1', lambda s: s.update(handoff='handoff/a.md'))
        self.assertEqual(state.load_session(self.ctx, 's1')['handoff'], 'handoff/a.md')

    def test_non_dict_state_is_empty(self) -> None:
        (self.ctx.state / 'global.json').write_text('[1, 2]')
        self.assertEqual(state.load_global(self.ctx), {})

    def test_touched_appends_in_order(self) -> None:
        state.add_touched(self.ctx, 's1', '/home/u/a b.py', 10.0)
        state.add_touched(self.ctx, 's1', '/home/u/日本語.md', 20.0)
        self.assertEqual(state.touched(self.ctx, 's1'), [(10.0, '/home/u/a b.py'), (20.0, '/home/u/日本語.md')])
        self.assertEqual(state.touched(self.ctx, 'other'), [])

    def test_session_id_cannot_leave_the_state_folder(self) -> None:
        state.update_session(self.ctx, '../../evil', lambda s: s.update(x=1))
        self.assertFalse((self.tmp / 'evil.json').exists())
        self.assertEqual(state.load_session(self.ctx, '../../evil'), {'x': 1})

    def test_lock_is_exclusive(self) -> None:
        with state.locked(self.ctx.state / 'x.lock') as first:
            with state.locked(self.ctx.state / 'x.lock', blocking=False) as second:
                self.assertTrue(first)
                self.assertFalse(second)
        with state.locked(self.ctx.state / 'x.lock', blocking=False) as third:
            self.assertTrue(third)

    def test_log_appends(self) -> None:
        state.log(self.ctx, 'one')
        state.log(self.ctx, 'two')
        lines = (self.ctx.state / 'sync.log').read_text().splitlines()
        self.assertEqual([line.split(' ', 2)[2] for line in lines], ['one', 'two'])

    def test_ready_needs_git_dir(self) -> None:
        self.assertFalse(Ctx(repo=self.tmp / 'none', state=self.tmp / 'st', host='h', home=self.tmp).ready())

    def test_make_pair_clones_share_history(self) -> None:
        a, b, _ = helpers.make_pair(self.tmp)
        self.assertTrue(a.ready() and b.ready())
        self.assertTrue((b.repo / '.gitattributes').read_text().startswith('memory/MEMORY.md merge=union'))
        self.assertEqual((a.host, b.host), ('laptop', 'desktop'))


if __name__ == '__main__':
    unittest.main()
