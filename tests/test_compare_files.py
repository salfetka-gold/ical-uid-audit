import contextlib
import io
import json
import re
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

    def test_reviewed_replacement_is_not_reported_as_a_comparison(self):
        self.old.write_bytes(calendar(('first', 'First', '20000101')))
        self.new.write_bytes(calendar(('second', 'Second', '20000102')))
        code, blocked = self.report()
        self.assertEqual((code, blocked['format_version'], blocked['compared']), (2, 1, 0))
        replacement = blocked['replacement']
        digest = replacement['fingerprint']
        self.assertRegex(digest, r'\A[0-9a-f]{64}\Z')
        self.assertEqual(replacement, {'fingerprint': digest, 'accepted': False})
        self.assertIn(
            f'Compare the new feed with the intended schedule. If the replacement is intended, '
            f'add {digest[:20]} to the accept file.', self.cli('--changes')[1],
        )
        for length in (20, 21, 64):
            with self.subTest(length=length):
                self.accept.write_text(f'{digest[:length]} # reviewed\n')
                code, approved = self.report('--accept', self.accept)
                expected = dict(blocked, replacement={**replacement, 'accepted': True})
                del expected['inconclusive_reason']
                self.assertEqual((code, approved), (0, expected))
        code, text, err = self.cli('--changes', '--accept', self.accept)
        self.assertEqual((code, err), (0, ''))
        self.assertIn(f'No events compared; replacement accepted | {digest[:20]}', text)
        self.assertNotIn('inconclusive:', text)
        code, text, err = self.cli('--json', '--uid-counts')
        self.assertEqual((code, err), (2, ''))
        self.assertNotIn('replacement', json.loads(text))
        self.assertEqual(self.cli('--json'), (2, '', 'ical-uid-audit: no unique event pairs to compare\n'))

    def test_replacement_covers_both_snapshots_and_survives_a_rebuild(self):
        first = event('past', 'Café match', start=';TZID=Test/Review:19980101T120000', extra='\n'.join((
            'DTEND;TZID=Test/Review:19980101T130000', 'RECURRENCE-ID;TZID=Test/Review:19980101T120000',
            'RRULE:FREQ=DAILY;COUNT=2', 'RDATE;TZID=Test/Review:19980110T120000',
            'EXDATE;TZID=Test/Review:19980111T120000', 'EXRULE:FREQ=WEEKLY;COUNT=2',
            'STATUS:CONFIRMED', 'LOCATION:Hall', 'URL:https://example.org/a', 'DESCRIPTION:old text',
            'GEO:15.0;20.0', 'X-SCHEDULE:details', 'CREATED:19980101T010000Z',
            'LAST-MODIFIED:19980101T020000Z', 'SEQUENCE:1',
            'BEGIN:VALARM', 'ACTION:DISPLAY', 'TRIGGER:-PT30M', 'DESCRIPTION:Reminder', 'END:VALARM', '',
        )))
        second = event('other', 'Another past event', start=':19980104T120000Z', extra='DURATION:PT1H\n')
        zone = (
            b'BEGIN:VTIMEZONE\r\nTZID:Test/Review\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\n'
            b'TZOFFSETFROM:+0100\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n'
        )

        def snapshot(*events):
            return file_bytes(*events).replace(b'END:VCALENDAR', zone + b'END:VCALENDAR')

        old = snapshot(first, second)
        new = snapshot(first.replace('UID:past', 'UID:new').replace('199801', '199901'),
                       second.replace('UID:other', 'UID:other-new').replace('199801', '199901'))
        self.old.write_bytes(old)
        self.new.write_bytes(new)
        code, report = self.report()
        digest = report['replacement']['fingerprint']
        self.assertEqual(code, 2)
        self.accept.write_text(digest)

        for path, original in ((self.old, old), (self.new, new)):
            start = original.index(b'BEGIN:VEVENT')
            end = original.index(b'BEGIN:VTIMEZONE')
            split = original.index(b'BEGIN:VEVENT', start + 1)
            rebuilt = original[:start] + original[split:end] + original[start:split] + original[end:]
            rebuilt = re.sub(rb'(DTSTAMP|CREATED|LAST-MODIFIED):[^\r\n]*', rb'\1:20010101T010101Z', rebuilt)
            rebuilt = rebuilt.replace(b'SEQUENCE:1', b'SEQUENCE:2').replace(b'Caf\xc3\xa9', b'Caf\xc3\r\n \xa9')
            path.write_bytes(rebuilt.replace(b'\r\n', b'\n'))
            self.assertEqual(self.report('--accept', self.accept)[0], 0)
            changes = (
                (b'UID:', b'UID:changed-'), (b'Caf', b'Other caf'), (b'T120000', b'T120100'),
                (b'T130000', b'T130100'), (b'DURATION:PT1H', b'DURATION:PT2H'),
                (b'RECURRENCE-ID;', b'RECURRENCE-ID;RANGE=THISANDFUTURE;'),
                (b'COUNT=2', b'COUNT=3'), (b'10T120000', b'12T120000'), (b'11T120000', b'13T120000'),
                (b'EXRULE:FREQ=WEEKLY', b'EXRULE:FREQ=MONTHLY'),
                (b'STATUS:CONFIRMED', b'STATUS:TENTATIVE'), (b'LOCATION:Hall', b'LOCATION:Room'),
                (b'URL:https://example.org/a', b'URL:https://example.org/b'), (b'old text', b'new text'),
                (b'GEO:15.0;20.0', b'GEO:15.000001;20.0'), (b'X-SCHEDULE:details', b'X-SCHEDULE:more'),
                (b'TRIGGER:-PT30M', b'TRIGGER:-PT15M'), (b'TZOFFSETTO:+0100', b'TZOFFSETTO:+0200'),
            )
            for before, after in changes:
                with self.subTest(path=path.name, property=before):
                    self.assertIn(before, original)
                    path.write_bytes(original.replace(before, after, 1))
                    code, result = self.report('--accept', self.accept)
                    self.assertEqual((code, result['unmatched_accept_entries']), (2, 1))
                    self.assertNotEqual(result['replacement']['fingerprint'], digest)
            path.write_bytes(original)

        # Keep the candidate path the same when reversing the event sets.
        self.old.write_bytes(new)
        self.new.write_bytes(old)
        code, result = self.report('--accept', self.accept)
        self.assertEqual((code, result['unmatched_accept_entries']), (2, 1))
        self.assertNotEqual(result['replacement']['fingerprint'], digest)

    def test_accepting_replacement_does_not_accept_snapshot_findings_or_errors(self):
        old = event('earlier', 'Old event', start=';VALUE=DATE:19980101')
        new = event('bad', 'Different event', start=';TZID=Undefined/Test:19980102T120000',
                    extra='GEO:invalid\n')
        self.old.write_bytes(file_bytes(old, old))
        self.new.write_bytes(file_bytes(new))
        code, blocked = self.report()
        self.assertEqual(code, 1)
        self.assertNotIn('inconclusive_reason', blocked)
        digest = blocked['replacement']['fingerprint']
        self.accept.write_text(digest)
        code, approved = self.report('--accept', self.accept)
        self.assertEqual(code, 1)
        self.assertTrue(approved['replacement']['accepted'])
        self.assertEqual(approved['issues'], blocked['issues'])
        self.assertEqual({g['kind'] for g in approved['issues']}, {'duplicate', 'geo', 'undefined_timezone'})

        self.accept.write_text('\n'.join([digest, *(g['fingerprint'] for g in blocked['issues'])]))
        self.assertEqual(self.report('--accept', self.accept)[0], 0)
        self.new.write_bytes(b'BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n')
        code, out, err = self.cli('--changes', '--json', '--accept', self.accept)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('contains no VEVENTs', err)

    def test_replacement_prefix_is_ambiguous_with_a_finding(self):
        old = event('earlier', 'Old event', start=';VALUE=DATE:19980101')
        self.old.write_bytes(file_bytes(old, old))
        self.new.write_bytes(calendar(('second', 'Second', '20000102')))
        _, report = self.report()
        (duplicate,) = report['issues']
        prefix = duplicate['fingerprint'][:20]
        collision = prefix + ('a' * 44 if duplicate['fingerprint'][20:] != 'a' * 44 else 'b' * 44)
        with patch('ical_uid_audit._replacement_fingerprint', return_value=collision):
            self.accept.write_text(prefix)
            code, out, err = self.cli('--changes', '--accept', self.accept)
            self.assertEqual((code, out), (2, ''))
            self.assertIn('ambiguous fingerprint prefix', err)
            self.accept.write_text(collision)
            code, accepted = self.report('--accept', self.accept)
        self.assertEqual(code, 1)
        self.assertTrue(accepted['replacement']['accepted'])
        self.assertFalse(accepted['issues'][0]['accepted'])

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
