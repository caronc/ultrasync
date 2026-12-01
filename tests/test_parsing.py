# -*- coding: utf-8 -*-

# Copyright (C) 2026 Chris Caron <lead2gold@gmail.com>
# All rights reserved.
#
# This code is licensed under the MIT License.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files(the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and / or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions :
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

import re
from datetime import datetime
from os.path import join
from os.path import dirname
from unittest import mock

import pytest
import requests

from ultrasync import UltraSync
from ultrasync.common import HISTORY_LANGUAGES
from ultrasync.common import NX595EVendor

# Disable logging for a cleaner testing output
import logging
logging.disable(logging.CRITICAL)

# Reference Directories
ZEROWIRE_VAR_DIR = \
    join(dirname(__file__), 'var', NX595EVendor.ZEROWIRE, 'general')
COMNAV_VAR_DIR = \
    join(dirname(__file__), 'var', NX595EVendor.COMNAV, '0.108')

# Every panel type the library supports
VENDORS = (
    NX595EVendor.ZEROWIRE,
    NX595EVendor.XGEN,
    NX595EVendor.XGEN8,
    NX595EVendor.COMNAV,
)


def _resp(content=b'', path=None, status_code=requests.codes.ok):
    """Return a mocked panel response built from bytes or a fixture file."""
    # Fixture files hold a real page captured from a panel
    if path:
        with open(path, 'rb') as f:
            content = f.read()

    obj = mock.Mock()
    obj.content = content
    obj.status_code = status_code
    return obj


def _drop(page, variable):
    """Return a panel page with one JavaScript variable removed."""
    # Rename the variable so the parser can no longer find it
    return re.sub(
        r'var {}\b'.format(variable).encode(),
        b'var removed', page)


@pytest.mark.parametrize('variable', (
    'zoneSequence', 'zoneStatus', 'zoneNames', 'ismaster', 'isinstaller'))
@mock.patch('requests.Session.post')
def test_zerowire_bad_zones_page(mock_post, variable):
    """Login fails when the ZeroWire zones page is missing a value."""
    area = _resp(path=join(ZEROWIRE_VAR_DIR, 'area.htm'))
    zones = _resp(path=join(ZEROWIRE_VAR_DIR, 'zones.htm'))
    zones.content = _drop(zones.content, variable)

    mock_post.side_effect = (area, zones)
    assert UltraSync().login() is False


@mock.patch('requests.Session.post')
def test_comnav_bad_zones_page(mock_post):
    """Login fails when the ComNav zones page has no zone states."""
    area = _resp(path=join(COMNAV_VAR_DIR, 'area.htm'))
    zones = _resp(path=join(COMNAV_VAR_DIR, 'zones.htm'))
    zones.content = _drop(zones.content, 'zoneStatus')

    mock_post.side_effect = (area, zones)
    assert UltraSync().login() is False


@pytest.mark.parametrize('variable', ('areaStatus', 'areaNames'))
@mock.patch('requests.Session.post')
def test_bad_area_page(mock_post, variable):
    """Login fails when the area page is missing a value."""
    area = _resp(path=join(ZEROWIRE_VAR_DIR, 'area.htm'))
    area.content = _drop(area.content, variable)

    mock_post.side_effect = (area,)
    assert UltraSync().login() is False


@mock.patch('requests.Session.post')
def test_zones_page_unreachable(mock_post):
    """Login fails when the zones page can not be fetched."""
    mock_post.side_effect = (
        _resp(path=join(ZEROWIRE_VAR_DIR, 'area.htm')),
        _resp(status_code=500),
    )
    assert UltraSync().login() is False


@mock.patch('requests.Session.post')
def test_area_page_refresh(mock_post):
    """Areas can be re-read from the panel after login."""
    mock_post.side_effect = (
        _resp(path=join(ZEROWIRE_VAR_DIR, 'area.htm')),
        _resp(path=join(ZEROWIRE_VAR_DIR, 'zones.htm')),
    )
    uobj = UltraSync()
    assert uobj.login() is True

    # The area page is fetched on its own this time
    mock_post.side_effect = (
        _resp(path=join(ZEROWIRE_VAR_DIR, 'area.htm')),)
    assert uobj._areas() is True
    assert mock_post.call_args_list[-1][0][0] == \
        'http://zerowire/user/area.htm'

    # The area page can not be fetched
    mock_post.side_effect = (_resp(status_code=500),)
    assert uobj._areas() is False


@pytest.mark.parametrize('vendor', VENDORS)
@mock.patch('requests.Session.post')
def test_panel_unreachable(mock_post, vendor):
    """Every panel read gives up quietly when the panel stops answering."""
    mock_post.return_value = _resp(status_code=500)

    # Without a session, each read first tries (and fails) to log in
    uobj = UltraSync()
    uobj.vendor = vendor
    assert uobj._zones() is False
    assert uobj._areas() is False
    assert uobj._sequence() is None
    assert uobj._zone_status_update(bank=0) is None
    assert uobj._area_status_update(bank=0) is None

    # With a session, each read gets an error reply instead
    uobj.session_id = 'ABCD'
    assert uobj._sequence() is None
    assert uobj._zone_status_update(bank=0) is None
    assert uobj._area_status_update(bank=0) is None


@mock.patch('requests.Session.post')
def test_comnav_extras_unreachable(mock_post):
    """ComNav history and outputs give up when the panel stops answering."""
    mock_post.return_value = _resp(status_code=500)

    # Without a session the login attempt fails first
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    assert uobj.history() is False
    assert uobj.output_control() is False

    # With a session the page request itself fails
    uobj.session_id = 'ABCD'
    assert uobj.history() is False
    assert uobj.output_control() is False


@mock.patch('requests.Session.post')
def test_comnav_history_formats(mock_post):
    """ComNav history copes with missing or unexpected event text."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    def _history(text):
        # Wrap event text the way the panel's history page does
        return _resp(
            '<textarea id="event" readonly>{}</textarea>'.format(text)
            .encode())

    # No event box on the page at all
    mock_post.side_effect = (_resp(b'<html></html>'),)
    assert uobj.history() is True
    assert uobj.history_data == {}

    # Too few lines to be an event
    mock_post.side_effect = (_history('Turn Off*\nAlarm'),)
    assert uobj.history() is True
    assert uobj.history_data == {}

    # An event whose date can not be read keeps its other details
    mock_post.side_effect = (
        _history('Turn Off*\nAlarm\nTest\nTime: 18:00\nDate: 99 Foo'),)
    assert uobj.history() is True
    assert uobj.history_data[1]['action'] == 'Turn Off'
    assert uobj.history_data[1]['user'] == 'Test'
    assert uobj.history_data[1]['timestamp'] is None

    # A date well ahead of today must be from last year
    class _June(datetime):
        """A datetime whose today is always the first of June 2026."""
        @classmethod
        def now(cls, tz=None):
            # Fixed so the test gives the same answer on any day it runs
            return cls(2026, 6, 1, 12, 0)

    mock_post.side_effect = (
        _history('Turn On*\nAlarm\nTest\nTime: 08:30\nDate: 15 Dec'),)
    with mock.patch('ultrasync.main.datetime', _June):
        assert uobj.history() is True

    assert uobj.history_data[1]['timestamp'] == '2025-12-15T08:30:00'


def _login(vendor_dir, area=None):
    """Return a logged in panel, optionally with its area page replaced."""
    # Each panel type is read from its own captured pages
    var_dir = join(dirname(__file__), 'var', *vendor_dir.split('/'))
    area_resp = _resp(path=join(var_dir, 'area.htm'))
    if area:
        area_resp.content = area(area_resp.content)

    replies = (area_resp, _resp(path=join(var_dir, 'zones.htm')))
    if vendor_dir.startswith(NX595EVendor.COMNAV):
        # ComNav also reads its outputs and history during login
        replies += (_resp(), _resp())

    with mock.patch('requests.Session.post', side_effect=replies):
        uobj = UltraSync()
        assert uobj.login() is True

    return uobj


def test_area_arm_state():
    """Each area reports whether it is armed away, armed stay or disarmed."""
    # Disarmed panels, whatever their status text says
    assert _login('zerowire/general').areas[0]['arm_state'] == 'disarm'
    assert _login('xgen/nxg64ip').areas[0]['status'] == 'Not Ready'
    assert _login('xgen/nxg64ip').areas[0]['arm_state'] == 'disarm'

    # Still armed away while an alarm or exit delay owns the status text
    uobj = _login('comnav/0.108-burglar-alarm-on')
    assert uobj.areas[0]['status'] == 'Burglar Alarm'
    assert uobj.areas[0]['arm_state'] == 'away'

    uobj = _login('zerowire/armed')
    assert uobj.areas[0]['status'] == 'Exit Delay 1'
    assert uobj.areas[0]['arm_state'] == 'away'

    # Turn on the stay (partial) bit of a real ZeroWire area page
    uobj = _login('zerowire/general', area=lambda page: page.replace(
        b'["010000000000', b'["010001000000'))
    assert uobj.areas[0]['status'] == 'Armed Stay'
    assert uobj.areas[0]['arm_state'] == 'stay'

    # Turn on the stay (partial) bit of a real ComNav area page
    uobj = _login('comnav/0.108', area=lambda page: page.replace(
        b'new Array(0,0,1,', b'new Array(0,1,1,'))
    assert uobj.areas[0]['status'] == 'Armed Stay'
    assert uobj.areas[0]['arm_state'] == 'stay'


class _December(datetime):
    """A datetime whose today is always the first of December 2026."""
    @classmethod
    def now(cls, tz=None):
        # Fixed so the test gives the same answer on any day it runs
        return cls(2026, 12, 1, 21, 0)


def _history_page(text):
    """Return a mocked ComNav history page holding one event."""
    # Wrap event text the way the panel's history page does
    return _resp(
        '<textarea id="event" readonly>{}</textarea>'.format(text).encode())


@pytest.mark.parametrize('text, expected', (
    # Arm and disarm events from a Dutch NX-595E
    ('Inschakelen\nthuis\nGebruiker 98\nTijd: 00:38\nDatum: 4 Okt', {
        'action': 'Inschakelen', 'area_name': 'thuis',
        'user': 'Gebruiker 98', 'timestamp': '2026-10-04T00:38:00'}),
    ('Uitschakelen\nthuis\nGebruiker 5\nTijd: 02:08\nDatum: 4 Okt', {
        'action': 'Uitschakelen', 'area_name': 'thuis',
        'user': 'Gebruiker 5', 'timestamp': '2026-10-04T02:08:00'}),
    # Alarm events name the zone on the second line
    ('Alarm\nwoonkamer\nthuis\nTijd: 15:22\nDatum: 3 Nov', {
        'action': 'Alarm', 'area_name': 'woonkamer',
        'user': 'thuis', 'timestamp': '2026-11-03T15:22:00'}),
    ('Alarm Herstellen\nwoonkamer\nthuis\nTijd: 15:25\nDatum: 3 Nov', {
        'action': 'Alarm Herstellen', 'area_name': 'woonkamer',
        'user': 'thuis', 'timestamp': '2026-11-03T15:25:00'}),
))
@mock.patch('requests.Session.post')
def test_comnav_history_dutch(mock_post, text, expected):
    """ComNav history reads the time and date of a Dutch event."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    mock_post.side_effect = (_history_page(text),)
    with mock.patch('ultrasync.main.datetime', _December):
        assert uobj.history() is True

    assert uobj.history_data == {1: expected}


@pytest.mark.parametrize('month, number', (
    ('Jan', 1), ('Feb', 2), ('Mrt', 3), ('Apr', 4), ('Mei', 5), ('Jun', 6),
    ('Jul', 7), ('Aug', 8), ('Sep', 9), ('Okt', 10), ('Nov', 11),
    ('Dec', 12), ('mrt', 3), ('MEI', 5),
))
@mock.patch('requests.Session.post')
def test_comnav_history_dutch_months(mock_post, month, number):
    """Every Dutch month name gives the right date."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    mock_post.side_effect = (_history_page(
        'Inschakelen\nthuis\nGebruiker 5\nTijd: 10:00\n'
        'Datum: 2 {}'.format(month)),)
    with mock.patch('ultrasync.main.datetime', _December):
        assert uobj.history() is True

    assert uobj.history_data[1]['timestamp'] == \
        '2026-{:02d}-02T10:00:00'.format(number)


@mock.patch('requests.Session.post')
def test_comnav_history_system_event(mock_post):
    """A 4-line system event without a user is skipped."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    # Dutch and English system events both give no history
    for text in (
            'Automatische test\nModule 0\nTijd: 09:00\nDatum: 22 Nov',
            'Auto Test\nModule 0\nTime: 09:00\nDate: 22 Nov'):
        mock_post.side_effect = (_history_page(text),)
        assert uobj.history() is True
        assert uobj.history_data == {}


@mock.patch('requests.Session.post')
def test_comnav_history_dutch_unknown_month(mock_post):
    """A Dutch date with an unknown month keeps the event without a time."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    # A spelling the panel was never seen to use, and a date with no month
    for date in ('2 Maa', '2'):
        mock_post.side_effect = (_history_page(
            'Inschakelen\nthuis\nGebruiker 5\nTijd: 10:00\n'
            'Datum: {}'.format(date)),)
        assert uobj.history() is True
        assert uobj.history_data[1]['user'] == 'Gebruiker 5'
        assert uobj.history_data[1]['timestamp'] is None


@mock.patch('requests.Session.post')
def test_comnav_history_english_capture(mock_post):
    """The English history page from a real ComNav panel reads the same."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    mock_post.side_effect = (
        _resp(path=join(COMNAV_VAR_DIR, 'history.htm')),)
    with mock.patch('ultrasync.main.datetime', _December):
        assert uobj.history() is True

    assert uobj.history_data == {1: {
        'action': 'Turn Off', 'area_name': 'Alarm', 'user': 'Test',
        'timestamp': '2026-07-14T18:00:00'}}


@mock.patch('requests.Session.post')
def test_comnav_history_new_language(mock_post):
    """A language added to the table is read with its own month names."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    # German shares the "Datum:" label with Dutch but spells months its own
    # way, so the time label decides which month names are used
    languages = dict(HISTORY_LANGUAGES)
    languages['de'] = {
        'time': 'Zeit:', 'date': 'Datum:', 'months': {
            'jan': 'Jan', 'feb': 'Feb', 'mrz': 'Mar', 'apr': 'Apr',
            'mai': 'May', 'jun': 'Jun', 'jul': 'Jul', 'aug': 'Aug',
            'sep': 'Sep', 'okt': 'Oct', 'nov': 'Nov', 'dez': 'Dec'}}

    mock_post.side_effect = (_history_page(
        'Scharf\nHaus\nBenutzer 5\nZeit: 10:00\nDatum: 2 Dez'),)
    with mock.patch('ultrasync.main.HISTORY_LANGUAGES', languages), \
            mock.patch('ultrasync.main.datetime', _December):
        assert uobj.history() is True

    assert uobj.history_data[1]['timestamp'] == '2026-12-02T10:00:00'


@mock.patch('requests.Session.post')
def test_comnav_history_unknown_language(mock_post):
    """An event in a language not in the table keeps it without a time."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    mock_post.side_effect = (_history_page(
        'Scharf\nHaus\nBenutzer 5\nZeit: 10:00\nDatum: 2 Dez'),)
    assert uobj.history() is True
    assert uobj.history_data[1]['user'] == 'Benutzer 5'
    assert uobj.history_data[1]['timestamp'] is None


@pytest.mark.parametrize('text', (
    '',
    'ABC',
    'ABC\nDEF\nGHI\nJKL\nMNO',
    'Tijd:\nDatum:\nTijd:\nDatum:',
    'a\nb\nc\nTijd:\nDatum:',
    'a\nb\nc\nTijd: 10:00\nDatum: 4',
    'a\nb\nc\nTijd: 10:00\nDatum: 4 Okt extra',
    'a\nb\nc\nTijd: ABC\nDatum: ABC DEF',
    'a\nb\nc\nTijd: 10:00\nDatum: 31 Feb',
    'a\nb\nc\nTijd: Datum:\nDatum: Tijd:',
))
@mock.patch('requests.Session.post')
def test_comnav_history_garbage(mock_post, text):
    """Unexpected history text never crashes and never gives a time."""
    uobj = UltraSync()
    uobj.vendor = NX595EVendor.COMNAV
    uobj.session_id = 'ABCD'

    mock_post.side_effect = (_history_page(text),)
    assert uobj.history() is True

    # Either no event at all, or an event without a time
    assert uobj.history_data == {} or \
        uobj.history_data[1]['timestamp'] is None
