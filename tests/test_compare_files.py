import contextlib
import io
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from ical_uid_audit import main
from test_audit import event, file_bytes
from test_history import LUNCH, TALK, calendar


class CompareFilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.old = root / 'private baseline.ics'
        self.new = root / 'private candidate.ics'
        self.accept = root / 'accept.txt'
        self.old.write_bytes(calendar(LUNCH, ('lost-event', 'Private loss', '20990102')))
        self.new.write_bytes(calendar(LUNCH))
        guard = patch('ical_uid_audit._git', side_effect=AssertionError('unexpected Git call'))
        guard.start()
        self.addCleanup(guard.stop)

    def cli(self, *flags, paths=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(['stable', *map(str, flags), '--', *map(str, paths or (self.old, self.new))])
        for private in (self.old.name, self.new.name, 'Private loss', 'lost-event'):
            self.assertNotIn(private, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def report(self, *flags):
        code, out, err = self.cli('--changes', '--json', *flags)
        self.assertEqual(err, '')
        return code, json.loads(out)

    def test_old_and_new_order_counts_and_acceptance(self):
        self.assertEqual(self.cli()[0], 0)
        code, report = self.report('--uid-counts')
        self.assertEqual(code, 1)
        self.assertEqual(set(report), {
            'mode', 'format_version', 'events', 'issues', 'compared', 'ambiguous_groups',
            'excluded_events', 'uid_counts', 'changes', 'unmatched_accept_entries',
            'unresolved_start_timezones', 'iana_timezones_without_definition',
        })
        self.assertEqual((report['mode'], report['format_version'], report['events']), ('stable', 1, [2, 1]))
        self.assertEqual(report['uid_counts'], {'before': 2, 'after': 1, 'added': 0, 'removed': 1, 'retained': 1})
        self.assertEqual(report['changes']['missing'], 1)
        (finding,) = report['issues']
        self.assertEqual((finding['kind'], finding['inputs'], finding['refs']), ('missing', [1, 2], [[1, 2]]))
        self.assertFalse(finding['accepted'])
        prefix = finding['fingerprint'][:20]
        self.assertIn(f'missing | inputs OLD -> NEW | count 1 | {prefix}', self.cli('--changes')[1])
        self.accept.write_text(prefix + ' # reviewed\n' + '0' * 20 + '\n')
        code, accepted = self.report('--accept', self.accept)
        self.assertEqual(code, 0)
        self.assertNotIn('uid_counts', accepted)
        self.assertEqual(accepted['issues'], [{**finding, 'accepted': True}])
        self.assertEqual(accepted['unmatched_accept_entries'], 1)

    def test_uses_one_current_utc_cutoff_for_both_snapshots(self):
        cutoff = datetime(2035, 2, 3, 12, tzinfo=UTC)
        same_day = event('lost-event', 'Private loss', start=';VALUE=DATE:20350203')
        elapsed = event('elapsed', 'Past timed event', start=':20350203T115959Z')
        kept = event('kept', 'Kept past event', start=':19980101T120000Z')
        self.old.write_bytes(file_bytes(same_day, elapsed, kept))
        self.new.write_bytes(file_bytes(kept))
        with patch('ical_uid_audit._utc_now', return_value=cutoff) as clock:
            code, report = self.report()
            clock.assert_called_once_with()
        self.assertEqual((code, report['changes']['upcoming']), (1, 1))
        self.assertEqual(report['issues'][0]['refs'], [[1, 1]])

    def test_explains_when_neither_snapshot_has_comparable_events(self):
        self.old.write_bytes(calendar(('first', 'First', '20000101')))
        self.new.write_bytes(calendar(('second', 'Second', '20000102')))
        code, report = self.report()
        self.assertEqual((code, report['issues']), (2, []))
        self.assertEqual(report['inconclusive_reason'], 'no_comparable_events')
        code, out, err = self.cli('--changes')
        self.assertEqual((code, err), (2, ''))
        self.assertIn('inconclusive: no comparable events in the two inputs', out)

    def test_zoned_wall_times_at_the_limits_of_the_four_digit_year(self):
        for old, new, code, eligible in (
            (';TZID=Etc/GMT-1:00010101T000000', ';TZID=Etc/GMT-1:00010101T000000', 0, 0),
            (';TZID=America/New_York:99991231T180000',
             ';TZID=America/New_York:99991231T200000', 1, 3),
            (';TZID=America/New_York:99991231T210000',
             ';TZID=America/New_York:99991231T230000', 1, 3),
        ):
            with self.subTest(old=old, new=new):
                self.old.write_bytes(file_bytes(*(event(str(i), str(i), start=old) for i in range(3))))
                self.new.write_bytes(file_bytes(*(event(str(i), str(i), start=new) for i in range(3))))
                result, report = self.report()
                self.assertEqual((result, report['changes']['shift_eligible']), (code, eligible))
                if code == 1:
                    self.assertEqual(report['issues'][0]['offsets'], [
                        {'count': 3, 'offset': 7200, 'unit': 'seconds'},
                    ])

    def test_invalid_or_missing_snapshot_is_not_a_first_release(self):
        for index, path in enumerate((self.old, self.new), 1):
            original = path.read_bytes()
            for bad in (None, b'', b'<html>Not found</html>', calendar()):
                with self.subTest(index=index, bad=bad):
                    if bad is None:
                        path.unlink()
                    else:
                        path.write_bytes(bad)
                    code, out, err = self.cli('--changes', '--json', '--uid-counts')
                    self.assertEqual((code, out), (2, ''))
                    self.assertIn(f'input {index}', err)
                    path.write_bytes(original)

    def test_truncated_snapshots_are_input_errors(self):
        feed = calendar(LUNCH)
        closing = feed.index(b'END:VCALENDAR')
        for index, path in enumerate((self.old, self.new), 1):
            self.old.write_bytes(feed)
            self.new.write_bytes(feed)
            for cut in (closing + len(b'END:VCAL'), closing, feed.index(b'SUMMARY:') + 4):
                with self.subTest(index=index, cut=cut):
                    path.write_bytes(feed[:cut])
                    code, out, err = self.cli('--changes', '--json')
                    self.assertEqual((code, out), (2, ''))
                    self.assertIn(f'input {index}', err)

    def test_every_cut_before_complete_closing_line_is_an_input_error(self):
        feed = calendar(LUNCH)
        complete = feed.index(b'END:VCALENDAR') + len(b'END:VCALENDAR')
        for index, path in enumerate((self.old, self.new), 1):
            self.old.write_bytes(feed)
            self.new.write_bytes(feed)
            for cut in range(complete):
                with self.subTest(index=index, cut=cut):
                    path.write_bytes(feed[:cut])
                    self.assertEqual(self.cli('--changes')[0], 2)

    def test_complete_closing_line_can_vary_in_case_and_line_endings(self):
        feed = calendar(LUNCH)
        self.old.write_bytes(feed)
        for newline in (b'\n', b'\r\n'):
            for suffix in (b'', newline, newline + b' \t' + newline):
                with self.subTest(newline=newline, suffix=suffix):
                    candidate = feed.replace(b'\r\n', newline).rstrip(b'\r\n')
                    self.new.write_bytes(candidate.replace(b'END:VCALENDAR', b'eNd:vCaLeNdAr') + suffix)
                    self.assertEqual(self.cli('--changes')[0], 0)

    def test_closing_line_must_be_the_last_non_blank_line(self):
        feed = calendar(LUNCH)
        self.old.write_bytes(feed)
        self.new.write_bytes(feed + b'X-EXTRA:trailing content\r\n')
        code, out, err = self.cli('--changes')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('input 2', err)

    def test_history_only_options_and_input_count(self):
        for flags, paths in (
            (['--changes'], [self.new]),
            (['--changes', '--allow-first'], [self.new]),
            (['--changes', '--revisions=2'], None),
            (['--changes', '--ref=main'], None),
            (['--accept', self.accept], None),
        ):
            with self.subTest(flags=flags, paths=paths):
                code, out, err = self.cli(*flags, paths=paths)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err)

    def test_accepted_version_issue_does_not_make_a_pair_conclusive(self):
        old = event('earlier', 'Old event', start=';VALUE=DATE:19980101')
        new = event('later', 'Different event', start=';VALUE=DATE:19980102')
        self.old.write_bytes(file_bytes(old, old))
        self.new.write_bytes(file_bytes(new))
        code, report = self.report()
        self.assertEqual(code, 1)
        (issue,) = report['issues']
        self.assertEqual((issue['kind'], issue['inputs']), ('duplicate', [1]))
        self.accept.write_text(issue['fingerprint'])
        code, report = self.report('--accept', self.accept)
        self.assertEqual(code, 2)
        self.assertTrue(report['issues'][0]['accepted'])

    def test_accepted_pair_issue_is_conclusive_without_matches(self):
        old = event('removed', 'Unique removed event', start=';VALUE=DATE:20990101')
        new = event('added', 'Distinct event', start=';VALUE=DATE:20990102')
        self.old.write_bytes(file_bytes(old))
        self.new.write_bytes(file_bytes(new))
        code, report = self.report()
        self.assertEqual((code, report['compared'], report['changes']['shift_eligible']), (1, 0, 0))
        (issue,) = report['issues']
        self.assertEqual((issue['kind'], issue['inputs']), ('missing', [1, 2]))
        self.accept.write_text(issue['fingerprint'])
        self.assertEqual(self.report('--accept', self.accept)[0], 0)
