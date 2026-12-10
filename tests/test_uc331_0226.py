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

# A real NX-596 (web page v0.226, Dutch) seen through a browser.  The
# browser saved the panel's replies as text, so their bytes were rebuilt
# from it and checked to give the very same text back.  One byte could not
# be saved: the high byte of the area status while arming Stay.  It is one
# of 0xC0 to 0xFF, so 0xC0 (both exit delays) is used.
#
# The same panel was later saved with the library's own debug dump, which
# keeps every reply byte for byte.  Its owner then ran the commands line
# by line and the area read as armed Stay (status 18) once the exit delay
# was over.  Names, session ids and the panel's serial number were
# replaced before either capture was saved here.

import os
from unittest import mock

import msgpack
import pytest
import requests

from ultrasync import UltraSync
from ultrasync.common import AlarmScene
from ultrasync.common import NX595EVendor

# Disable logging for a cleaner testing output
import logging
logging.disable(logging.CRITICAL)

# Our capture folder, recorded in the browser while using the panel's
# own page (logging in, arming Stay, disarming, logging out)
CAPTURE = os.path.join(
    os.path.dirname(__file__), 'var', 'uc331', '0.226-arm-stay-disarm')

# The same panel, saved by the library's own debug dump (reads only,
# exact bytes)
DUMP = os.path.join(
    os.path.dirname(__file__), 'var', 'uc331', '0.226-disarmed')

# The session id in the capture
SESSION = '0123456789ABCDEF0123456789ABCDEF'

# Request numbers seen in the capture
AREAS_GET, AREAS_SET, ZONES_GET, LOGOUT = 0, 1, 2, 16

# Request numbers only the debug dump sends
SESSION_POLL, EVLOG_GET_PREV = 15, 20


def _capture(name, folder=CAPTURE):
    """Return the bytes of one captured file."""
    with open(os.path.join(folder, name), 'rb') as f:
        return f.read()


def _resp(content=b'', status_code=requests.codes.ok):
    """Return a mocked panel response."""
    obj = mock.Mock()
    obj.content = content
    obj.status_code = status_code
    return obj


class CapturedPanel(object):
    """The captured NX-596, answering by address and request number."""

    def __init__(self):
        # The page the panel answers a login with
        self.login_page = _capture('login.cgi.htm')

        # The normal reply to each request number
        self.replies = {
            AREAS_GET: _capture('data.json.areas_get.msgpack'),
            AREAS_SET: _capture('data.json.areas_get.msgpack'),
            ZONES_GET: _capture('data.json.zones_get.msgpack'),
        }

        # Replies to hand out once, by request number, before the normal one
        self.once = {}

        # Every raw data.json request body
        self.raw = []

        # How many times a login was asked for
        self.logins = 0

    def __call__(self, url, data=None, **kwargs):
        """Answer one POST."""
        if url.endswith('/login.cgi'):
            self.logins += 1
            return _resp(self.login_page)

        # Everything else is a MessagePack request to data.json
        assert url.endswith('/data.json')
        self.raw.append(data)
        command = msgpack.unpackb(data, raw=False)['cmd']
        if self.once.get(command):
            return self.once[command].pop(0)

        # The panel logs a session out with a redirect to its login page
        if command == LOGOUT:
            return _resp(b'', requests.codes.moved_permanently)

        return _resp(self.replies[command])

    def commands(self):
        """The request numbers sent, in order."""
        return [msgpack.unpackb(r, raw=False)['cmd'] for r in self.raw]


@pytest.fixture
def panel():
    """The captured NX-596 answering every POST."""
    fake = CapturedPanel()
    with mock.patch('requests.Session.post', side_effect=fake):
        yield fake


@pytest.fixture
def dumped_panel():
    """The same NX-596 answering with the replies from its debug dump."""
    fake = CapturedPanel()
    fake.login_page = _capture('login.cgi.htm', DUMP)
    fake.replies = {
        AREAS_GET: _capture('areas.msgpack', DUMP),
        ZONES_GET: _capture('zones.msgpack', DUMP),
        SESSION_POLL: _capture('session_poll.msgpack', DUMP),
        EVLOG_GET_PREV: _capture('events.msgpack', DUMP),
    }
    with mock.patch('requests.Session.post', side_effect=fake):
        yield fake


def _area_status(content, st):
    """Return an area reply with the first area's status changed."""
    # The reply is one MessagePack object followed by a newline
    unpacker = msgpack.Unpacker(raw=False)
    unpacker.feed(content)
    reply = next(unpacker)
    reply['areas'][0]['st'] = st
    return msgpack.packb(reply, use_bin_type=False) + b'\n'


def _login(panel):
    """Log in to the captured panel and forget the login's own requests."""
    uobj = UltraSync(host='nx596', user='test', pin='0000')
    assert uobj.login() is True
    panel.raw.clear()
    return uobj


def test_uc331_0226_login(panel):
    """The captured NX-596 logs in and reads its area and zones."""
    uobj = UltraSync(host='nx596', user='test', pin='0000')
    assert uobj.login() is True
    assert uobj.vendor == NX595EVendor.UC331
    assert uobj.version == '0.226'
    assert uobj.session_id == SESSION

    # Both reads are byte for byte what the panel's own page sent
    assert panel.raw == [
        _capture('data.json.areas_get.request.msgpack'),
        _capture('data.json.zones_get.request.msgpack')]

    # One area in use, disarmed and ready ("Gereed" on the panel's page)
    details = uobj.details(max_age_sec=60)
    assert [(a['bank'], a['name'], a['status'], a['arm_state'],
             a['priority']) for a in details['areas']] == [
        (0, 'THUIS', 'Ready', 'disarm', 5)]

    # Eight zones in use out of 48
    assert [z['name'] for z in details['zones']] == [
        '1.IR', '2.IR', '3.IR', '4.IR', '5.BRAND', '6.BRAND', '7.HOLD UP',
        '8.']

    # Zone 3 carries a status bit the panel's own page has no text for,
    # so it shows Ready there too
    zone = details['zones'][2]
    assert zone['bank_state'] == 512
    assert (zone['status'], zone['priority']) == ('Ready', 5)
    assert not any(zone['states'].values())


def test_uc331_0226_arm_stay_and_disarm(panel):
    """Arming Stay and disarming send what the panel's own page sent."""
    uobj = _login(panel)

    # The panel answers a command with its area list
    panel.once[AREAS_SET] = [
        _resp(_capture('data.json.areas_set.stay.msgpack'))]
    assert uobj.set_alarm(areas=1, state=AlarmScene.STAY) is True
    assert panel.raw == [
        _capture('data.json.areas_set.stay.request.msgpack')]

    # While its exit delay runs the area already reads as armed Stay
    panel.replies[AREAS_GET] = _capture('data.json.areas_set.stay.msgpack')
    assert uobj.update(max_age_sec=0) is True
    area = uobj.areas[0]
    assert (area['status'], area['arm_state']) == ('Exit Delay 1', 'stay')
    assert area['states']['exit1'] is True
    assert area['states']['exit2'] is True

    # Disarm, and the area is ready again
    panel.raw.clear()
    panel.replies[AREAS_GET] = _capture('data.json.areas_get.msgpack')
    assert uobj.set_alarm(areas=1, state=AlarmScene.DISARMED) is True
    assert panel.raw == [
        _capture('data.json.areas_set.disarm.request.msgpack')]
    assert uobj.update(max_age_sec=0) is True
    assert (uobj.areas[0]['status'], uobj.areas[0]['arm_state']) == (
        'Ready', 'disarm')


def test_uc331_0226_lost_session_logs_in_again(panel):
    """A read answered with the panel's redirect logs in again."""
    uobj = _login(panel)
    panel.once[AREAS_GET] = [_resp(b'', requests.codes.moved_permanently)]
    assert uobj.update(max_age_sec=0) is True

    # Lost read, the login's own reads, then the read again
    assert panel.logins == 2
    assert panel.commands() == [
        AREAS_GET, AREAS_GET, ZONES_GET, AREAS_GET, ZONES_GET]


def test_uc331_0226_command_after_lost_session(panel):
    """A command answered with the panel's redirect is never sent twice."""
    uobj = _login(panel)
    panel.once[AREAS_SET] = [_resp(b'', requests.codes.moved_permanently)]
    assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is False

    # Sent once, with no new login, and the old session is forgotten
    assert panel.commands() == [AREAS_SET]
    assert panel.logins == 1
    assert uobj.session_id is None

    # The next poll logs in again
    assert uobj.update(max_age_sec=0) is True
    assert panel.logins == 2


def test_uc331_0226_logout(panel):
    """Logging out sends the captured request and takes the redirect."""
    uobj = _login(panel)
    assert uobj.logout() is True
    assert panel.raw == [_capture('data.json.logout.request.msgpack')]
    assert uobj.session_id is None


def test_uc331_0226_wrong_pin():
    """A refused login (a redirect back to the login page) fails."""
    with mock.patch('requests.Session.post', return_value=_resp(
            b'', requests.codes.moved_permanently)) as mock_post:
        uobj = UltraSync(host='nx596', user='test', pin='1234')
        assert uobj.login() is False

    assert uobj.vendor == 'Unknown'
    assert uobj.session_id is None
    assert mock_post.call_count == 1


def test_uc331_0226_dump_details(dumped_panel):
    """The debug dump reads the way the panel's owner saw it printed."""
    uobj = UltraSync(host='nx596', user='test', pin='0000')
    assert uobj.login() is True
    assert uobj.session_id == SESSION
    details = uobj.details(max_age_sec=60)

    # One area in use, disarmed and ready
    assert details['areas'] == [{
        'arm_state': 'disarm',
        'bank': 0,
        'bank_state': 20,
        'name': 'THUIS',
        'priority': 5,
        'sequence': 1,
        'states': {
            'armed': False,
            'chime': False,
            'exit1': False,
            'exit2': False,
            'partial': False,
        },
        'status': 'Ready',
    }]

    # Eight zones in use out of 48, all ready.  Zone 3 still carries the
    # status bit the panel's own page has no text for.
    assert [(z['bank'], z['name'], z['bank_state'], z['status'],
             z['priority'], z['sequence']) for z in details['zones']] == [
        (0, '1.IR ZONE 1', 0, 'Ready', 5, 1),
        (1, '2.IR ZONE 2', 0, 'Ready', 5, 1),
        (2, '3.IR ZONE 3', 512, 'Ready', 5, 1),
        (3, '4.IR ZONE 4', 0, 'Ready', 5, 1),
        (4, '5.BRAND ZONE 5', 0, 'Ready', 5, 1),
        (5, '6.BRAND ZONE 6', 0, 'Ready', 5, 1),
        (6, '7.HOLD UP', 0, 'Ready', 5, 1),
        (7, '8.SABO ZONE 8', 0, 'Ready', 5, 1)]
    assert not any(
        any(z['states'].values()) for z in details['zones'])

    # This panel has no outputs or history the library reads
    assert details['outputs'] == []
    assert details['history_data'] == []


def test_uc331_0226_armed_stay(dumped_panel):
    """An area armed Stay after its exit delay reads as Armed Stay."""
    dumped_panel.replies[AREAS_GET] = _area_status(
        _capture('areas.msgpack', DUMP), 18)
    uobj = UltraSync(host='nx596', user='test', pin='0000')
    assert uobj.login() is True

    # Status 18 is Stay plus Ready, with no exit delay left
    area = uobj.details(max_age_sec=60)['areas'][0]
    assert (area['bank_state'], area['status'], area['arm_state'],
            area['priority']) == (18, 'Armed Stay', 'stay', 3)
    assert area['states'] == {
        'armed': False,
        'chime': False,
        'exit1': False,
        'exit2': False,
        'partial': True,
    }


@mock.patch('requests.Session.get', return_value=_resp(b'var x = 1;'))
def test_uc331_0226_debug_dump(mock_get, dumped_panel, tmpdir):
    """A new debug dump of the same panel saves the very same files."""
    uobj = _login(dumped_panel)
    path = str(tmpdir.join('panel'))
    assert uobj.debug_dump(path=path) is None

    # Only the reads the panel's own pages make were sent
    assert dumped_panel.commands() == [
        AREAS_GET, ZONES_GET, SESSION_POLL, EVLOG_GET_PREV]

    # The login page and every raw reply are saved byte for byte
    for name in ('login.cgi.htm', 'areas.msgpack', 'zones.msgpack',
                 'session_poll.msgpack', 'events.msgpack'):
        with open(os.path.join(path, name), 'rb') as f:
            assert f.read() == _capture(name, DUMP), name

    # The same 17 scripts the real dump saved were each read once
    assert mock_get.call_count == 17
    assert os.path.isfile(os.path.join(
        path, 'uc331', 'v_uc331_0.226', 'scripts', 'controllers',
        'main.js'))
