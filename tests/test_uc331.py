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

# No real NX-596 (UC331) capture exists yet.  The fake panel below answers
# the way the panel's own web page (main.js, saved on branch
# comnav-uc331-support) expects it to.  Replace it with a real capture once
# one arrives.

import json
import os
from unittest import mock
from zipfile import ZipFile

import msgpack
import pytest
import requests

from ultrasync import UltraSync
from ultrasync.common import AlarmScene
from ultrasync.common import NX595EVendor

# Disable logging for a cleaner testing output
import logging
logging.disable(logging.CRITICAL)

# The session id the fake panel hands out
SESSION = '0123456789abcdef0123456789abcdef'

# A logged in page shaped like the call main.js expects:
#   setNamePin(name, ?, session, user level, language, region, is_app)
# The second value may be the PIN, so the debug dump must hide it.
LOGIN_PAGE = (
    "<script src='uc331/v_uc331_0.226/scripts/controllers/main.js'>"
    "</script>\n"
    "<script src=\"../../etc/passwd.js\"></script>\n"
    "<script>setNamePin('hass','5150','{}',4,'0','2','0');</script>\n"
).format(SESSION)

# The AREAS_GET request the panel's own msgpack.js builds for the session
# above (made by running that script in node)
AREAS_GET_BYTES = bytes.fromhex(
    '83a27365da002030313233343536373839616263646566'
    '30313233343536373839616263646566a3636d6400a2646181a0a0')


def _resp(content=b'', status_code=requests.codes.ok):
    """Return a mocked panel response."""
    obj = mock.Mock()
    obj.content = content
    obj.status_code = status_code
    return obj


class FakePanel(object):
    """An NX-596 that answers by address and request number."""

    def __init__(self):
        # Three areas in use, one unused, and the state bits of each
        self.areas = [
            {'id': 0, 'na': 'Home', 'st': 16 | 4},
            {'id': 1, 'na': '', 'st': 2},
            {'id': 2, 'na': 'Shop', 'st': 256 | 4},
            {'id': 3, 'na': '!', 'st': 0},
        ]

        # Zones, including an unnamed one and an unused one
        self.zones = [
            {'id': 0, 'na': 'Front Door', 'st': 0},
            {'id': 1, 'na': '', 'st': 1},
            {'id': 2, 'na': '!', 'st': 0},
            {'id': 3, 'na': 'Window', 'st': 2},
        ]

        # Replies to hand out once, by request number, before the normal one
        self.once = {}

        # Every data.json request, decoded
        self.sent = []

        # Every raw data.json request body
        self.raw = []

        # How many times a login was asked for
        self.logins = 0

    def reply(self, command):
        """The normal reply to a request number."""
        if command in (0, 1):
            return {'areas': self.areas, 'sys': 'System OK'}

        if command in (2, 3):
            return self.zones

        return {'error': {'code': 1, 'message': 'Program Success'}}

    def __call__(self, url, data=None, **kwargs):
        """Answer one POST."""
        if url.endswith('/login.cgi'):
            self.logins += 1
            return _resp(LOGIN_PAGE.encode('utf-8'))

        # Everything else is a MessagePack request to data.json
        assert url.endswith('/data.json')
        self.raw.append(data)
        request = msgpack.unpackb(data, raw=False)
        self.sent.append(request)

        command = request['cmd']
        if self.once.get(command):
            return self.once[command].pop(0)

        return _resp(msgpack.packb(self.reply(command), use_bin_type=False))

    def commands(self):
        """The request numbers sent, in order."""
        return [r['cmd'] for r in self.sent]


@pytest.fixture
def panel():
    """A fake NX-596 answering every POST."""
    fake = FakePanel()
    with mock.patch('requests.Session.post', side_effect=fake):
        yield fake


def _login(panel):
    """Log in to the fake panel and forget the login's own requests."""
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is True
    panel.sent.clear()
    panel.raw.clear()
    return uobj


def test_uc331_login(panel):
    """An NX-596 login is found and reads its areas and zones."""
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is True
    assert uobj.vendor == NX595EVendor.UC331
    assert uobj.version == '0.226'
    assert uobj.session_id == SESSION

    # The first request is byte for byte what the panel's own page sends
    assert panel.raw[0] == AREAS_GET_BYTES
    assert panel.commands() == [0, 2]

    # Unused areas and zones are skipped and empty names filled in
    details = uobj.details(max_age_sec=60)
    assert [(a['bank'], a['name']) for a in details['areas']] == [
        (0, 'Home'), (1, 'Area 2'), (2, 'Shop')]
    assert [(z['bank'], z['name']) for z in details['zones']] == [
        (0, 'Front Door'), (1, 'Sensor 2'), (3, 'Window')]

    # Each area shows its status and arm mode
    assert [(a['status'], a['arm_state'], a['priority'])
            for a in details['areas']] == [
        ('Ready', 'disarm', 5),
        ('Armed Stay', 'stay', 3),
        ('Not Ready', 'disarm', 6)]

    # Each zone shows its status, and its flags by name
    zones = {z['bank']: z for z in details['zones']}
    assert zones[0]['status'] == 'Ready'
    assert zones[1]['status'] == 'Not Ready'
    assert zones[3]['status'] == 'Ready'
    assert zones[3]['states']['bypass'] is True
    assert zones[3]['priority'] == 3


@pytest.mark.parametrize('st,status,arm_state,priority', [
    (0, 'Ready', 'disarm', 6),
    (1, 'Armed Away', 'away', 4),
    (1 | 16384, 'Exit Delay 1', 'away', 4),
    (2 | 32768, 'Exit Delay 2', 'stay', 3),
    (1 | 65536, 'Entry Delay', 'away', 4),
    (1 | 32, 'Burglar Alarm', 'away', 1),
    (4096, 'Fire Alarm', 'disarm', 1),
    (64 | 16, 'Sensor Bypass', 'disarm', 3),
    (128, 'Sensor Trouble', 'disarm', 2),
    (512, 'Sensor Tamper', 'disarm', 2),
    (1024, 'Sensor Low Battery', 'disarm', 2),
    (2048, 'Sensor Supervision', 'disarm', 2),
    (8192, 'Fire Trouble', 'disarm', 6),
])
def test_uc331_area_status(panel, st, status, arm_state, priority):
    """Each area status bit gives the matching status text."""
    panel.areas = [{'id': 0, 'na': 'Home', 'st': st}]
    uobj = _login(panel)
    area = uobj.areas[0]
    assert area['status'] == status
    assert area['arm_state'] == arm_state
    assert area['priority'] == priority

    # The status text is always a plain string
    assert isinstance(area['status'], str)


@pytest.mark.parametrize('st,status,priority', [
    (0, 'Ready', 5),
    (64 | 1, 'Alarm', 1),
    (16, 'Tamper', 2),
    (8, 'Trouble', 2),
    (32, 'Low Battery', 2),
    (1 | 2, 'Not Ready', 4),
    (4, 'Ready', 5),
])
def test_uc331_zone_status(panel, st, status, priority):
    """Each zone status bit gives the matching status text."""
    panel.zones = [{'id': 0, 'na': 'Door', 'st': st}]
    uobj = _login(panel)
    assert uobj.zones[0]['status'] == status
    assert uobj.zones[0]['priority'] == priority


def test_uc331_sequence_moves_on_change(panel):
    """A sequence only moves when the panel's status bits change."""
    uobj = _login(panel)
    area_seq = uobj.areas[0]['sequence']
    zone_seq = uobj.zones[0]['sequence']

    # Nothing changed, so nothing moves
    assert uobj.update(max_age_sec=0) is True
    assert uobj.areas[0]['sequence'] == area_seq
    assert uobj.zones[0]['sequence'] == zone_seq

    # Area 1 arms and the front door opens
    panel.areas[0]['st'] = 1
    panel.zones[0]['st'] = 1
    assert uobj.update(max_age_sec=0) is True
    assert uobj.areas[0]['sequence'] == area_seq + 1
    assert uobj.zones[0]['sequence'] == zone_seq + 1
    assert uobj.areas[0]['arm_state'] == AlarmScene.AWAY

    # Each poll reads the areas, then the zones
    assert panel.commands() == [0, 2, 0, 2]


@pytest.mark.parametrize('state,function', [
    (AlarmScene.AWAY, 0),
    (AlarmScene.STAY, 1),
    (AlarmScene.DISARMED, 2),
])
def test_uc331_set_alarm(panel, state, function):
    """Arming and disarming one area sends its bit and the command."""
    panel.areas[2]['st'] = 16
    uobj = _login(panel)
    assert uobj.set_alarm(areas=3, state=state) is True
    assert panel.sent == [{
        'se': SESSION, 'cmd': 1, 'da': {'': '', 'id': 4, 'cmd': function}}]


def test_uc331_set_alarm_every_area(panel):
    """With no area given, every area the panel reported is sent."""
    uobj = _login(panel)
    assert uobj.set_alarm(state=AlarmScene.DISARMED) is True
    assert [r['da']['id'] for r in panel.sent] == [1, 2, 4]


def test_uc331_set_alarm_already_armed(panel):
    """An area already armed that way is not armed again."""
    uobj = _login(panel)

    # Area 2 is already armed Stay
    assert uobj.set_alarm(areas=2, state=AlarmScene.STAY) is True
    assert panel.sent == []

    # Disarm is always sent
    assert uobj.set_alarm(areas=2, state=AlarmScene.DISARMED) is True
    assert panel.commands() == [1]


@pytest.mark.parametrize('state', [
    AlarmScene.FIRE, AlarmScene.MEDICAL, AlarmScene.PANIC])
def test_uc331_refuses_emergency_scenes(panel, state):
    """Fire, medical and panic send nothing to an NX-596."""
    uobj = _login(panel)
    assert uobj.set_alarm(areas=1, state=state) is False
    assert panel.sent == []


def test_uc331_refuses_area_9(panel):
    """Areas past 8 can't be picked on an NX-596, so nothing is sent."""
    panel.areas.append({'id': 8, 'na': 'Nine', 'st': 16})
    uobj = _login(panel)
    assert uobj.set_alarm(areas=9, state=AlarmScene.AWAY) is False
    assert uobj.set_chime(areas=9, state=True) is False
    assert panel.sent == []


def test_uc331_refused_command(panel):
    """A command the panel refuses fails."""
    uobj = _login(panel)
    panel.once[1] = [_resp(msgpack.packb(
        {'error': {'code': 3, 'message': 'Not Allowed'}}))]
    assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is False

    # An error entry that isn't a dict is a failure too
    panel.once[1] = [_resp(msgpack.packb({'error': 'oops'}))]
    assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is False


def test_uc331_program_success(panel):
    """A "Program Success" reply counts as a command that worked."""
    uobj = _login(panel)
    panel.once[1] = [_resp(msgpack.packb(
        {'error': {'code': 1, 'message': 'Program Success'}}))]
    assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is True


@pytest.mark.parametrize('status_code,content', [
    (requests.codes.not_found, b''),
    (requests.codes.found, b''),
    (requests.codes.ok, b'<html>login</html>'),
])
def test_uc331_command_never_sent_twice(panel, status_code, content):
    """A command whose session was lost fails without being sent again."""
    uobj = _login(panel)
    panel.once[1] = [_resp(content, status_code)]
    assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is False

    # Sent once, with no new login, and the old session is forgotten
    assert panel.commands() == [1]
    assert panel.logins == 1
    assert uobj.session_id is None

    # The next poll logs in again
    assert uobj.update(max_age_sec=0) is True
    assert panel.logins == 2


def test_uc331_command_connection_error(panel):
    """A command that could not be sent fails and keeps the session."""
    uobj = _login(panel)
    with mock.patch('requests.Session.post', side_effect=[
            requests.exceptions.ConnectionError()]):
        assert uobj.set_alarm(areas=1, state=AlarmScene.AWAY) is False

    assert uobj.session_id == SESSION
    assert panel.logins == 1


def test_uc331_command_server_error(panel):
    """A command answered with a server error fails."""
    uobj = _login(panel)
    panel.once[3] = [_resp(b'', requests.codes.server_error)]
    assert uobj.set_zone_bypass(zone=1, state=True) is False
    assert panel.commands() == [3]


def test_uc331_read_logs_in_again(panel):
    """A read whose session was lost logs in again and reads once more."""
    uobj = _login(panel)
    panel.once[0] = [_resp(b'', requests.codes.not_found)]
    assert uobj.update(max_age_sec=0) is True

    # Lost read, the login's own reads, then the read again
    assert panel.logins == 2
    assert panel.commands() == [0, 0, 2, 0, 2]


def test_uc331_read_fails_when_login_fails(panel):
    """A lost read fails when the panel won't take a new login."""
    uobj = _login(panel)
    with mock.patch('requests.Session.post', side_effect=[
            _resp(b'', requests.codes.not_found),
            _resp(b'nope')]):
        assert uobj.update(max_age_sec=0) is False

    assert uobj.session_id is None


def test_uc331_set_chime(panel):
    """Chime on and off are separate commands."""
    uobj = _login(panel)
    assert uobj.set_chime(areas=1, state=True) is True
    assert uobj.set_chime(areas=1, state=False) is True
    assert [r['da'] for r in panel.sent] == [
        {'': '', 'id': 1, 'cmd': 3},
        {'': '', 'id': 1, 'cmd': 4}]

    # A refused chime fails
    panel.once[1] = [_resp(msgpack.packb({'error': {'code': 2}}))]
    assert uobj.set_chime(areas=1, state=True) is False


def test_uc331_zone_bypass(panel):
    """Bypass and unbypass are separate commands for one zone."""
    uobj = _login(panel)
    assert uobj.set_zone_bypass(zone=4, state=True) is True
    assert uobj.set_zone_bypass(zone=4, state=False) is True
    assert [r['da'] for r in panel.sent] == [
        {'': '', 'id': 3, 'cmd': 0},
        {'': '', 'id': 3, 'cmd': 1}]


def test_uc331_extra_bytes_after_reply(panel):
    """Extra bytes after a complete reply are ignored."""
    panel.once[0] = [_resp(msgpack.packb(
        {'areas': panel.areas}, use_bin_type=False) + b'\x00\x00')]
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is True
    assert len(uobj.areas) == 3


def test_uc331_zones_inside_a_dict(panel):
    """Zones sent inside a "zones" entry are read the same way."""
    panel.once[2] = [_resp(msgpack.packb({'zones': panel.zones}))]
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is True
    assert sorted(uobj.zones) == [0, 1, 3]


def test_uc331_broken_entries_are_skipped(panel):
    """Area and zone entries missing an id or status are skipped."""
    panel.areas.append({'id': 'x', 'na': 'Bad', 'st': 0})
    panel.areas.append('junk')
    panel.zones.append({'id': 9, 'na': 7})
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is True
    assert sorted(uobj.areas) == [0, 1, 2]
    assert sorted(uobj.zones) == [0, 1, 3]


@pytest.mark.parametrize('command,content', [
    # Not MessagePack at all
    (0, b'\xc1'),
    # An area reply with no "areas" list
    (0, msgpack.packb({'sys': 'System OK'})),
    # A zone reply that isn't a list
    (2, msgpack.packb('nothing')),
])
def test_uc331_unreadable_reply(panel, command, content):
    """A reply that can't be read fails the login but keeps the session."""
    panel.once[command] = [_resp(content)]
    uobj = UltraSync(host='nx596', user='hass', pin='5150')
    assert uobj.login() is False
    assert uobj.vendor == NX595EVendor.UC331
    assert uobj.session_id == SESSION


@pytest.mark.parametrize('page', [
    # No session at all (a refused PIN)
    '<html>Sign in</html>',
    # The function definition only, with no session handed over
    'function setNamePin(e,b,a,c,g,d,f){name=e}',
    # Two values that could be the session
    "setNamePin('{0}','x','{0}',4,'0','2','0')".format(SESSION),
])
def test_uc331_not_logged_in(page):
    """A login page without exactly one session is not an NX-596 login."""
    with mock.patch('requests.Session.post',
                    return_value=_resp(page.encode('utf-8'))) as mock_post:
        uobj = UltraSync(host='nx596', user='hass', pin='5150')
        assert uobj.login() is False

    assert uobj.vendor == 'Unknown'
    assert uobj.session_id is None
    assert mock_post.call_count == 1


@pytest.mark.parametrize('status_code', [
    requests.codes.ok, requests.codes.found, requests.codes.not_found])
def test_uc331_logout(panel, status_code):
    """Logging out sends the panel's own logout request once."""
    uobj = _login(panel)
    panel.once[16] = [_resp(b'', status_code)]
    assert uobj.logout() is True
    assert panel.sent == [{'se': SESSION, 'cmd': 16, 'da': {'': ''}}]
    assert uobj.session_id is None

    # Nothing is left to log out of
    assert uobj.logout() is True
    assert panel.commands() == [16]


def test_uc331_logout_failure(panel):
    """A failed logout is reported and never logs in again."""
    uobj = _login(panel)
    panel.once[16] = [_resp(b'', requests.codes.server_error)]
    assert uobj.logout() is False
    assert uobj.session_id is None

    uobj = _login(panel)
    with mock.patch('requests.Session.post', side_effect=[
            requests.exceptions.ConnectionError()]):
        assert uobj.logout() is False

    assert panel.logins == 2


def _script(url, **kwargs):
    """Answer a script request from the dump."""
    return _resp(b'var main = 1;')


@mock.patch('requests.Session.get', side_effect=_script)
def test_uc331_debug_dump_zip(mock_get, panel, tmpdir):
    """A dump saves the login page, raw replies and scripts."""
    uobj = _login(panel)

    # Track how far the progress bar was moved
    progress = mock.Mock()
    path = str(tmpdir.join('panel'))
    assert uobj.debug_dump(path=path, compress=True, progress=progress) \
        is None

    with ZipFile('{}.zip'.format(path)) as myzip:
        files = {
            os.path.relpath(n, 'panel'): myzip.read(n)
            for n in myzip.namelist()}

    assert sorted(files) == [
        'areas.json', 'areas.msgpack', 'events.json', 'events.msgpack',
        'login.cgi.htm', 'session_poll.json', 'session_poll.msgpack',
        'uc331/v_uc331_0.226/scripts/controllers/main.js',
        'zones.json', 'zones.msgpack']

    # The PIN never reaches the dump, everything else is kept
    page = files['login.cgi.htm'].decode('utf-8')
    assert '5150' not in page
    assert "setNamePin('hass','0000','{}'".format(SESSION) in page

    # Raw replies are kept as sent, and readable copies made of them
    assert msgpack.unpackb(files['areas.msgpack'], raw=False)['areas'] == \
        panel.areas
    assert json.loads(files['zones.json'].decode('utf-8')) == panel.zones

    # Only the reads the panel's own pages make were sent, never a
    # command, a PIN or a setting
    assert panel.commands() == [0, 2, 15, 20]
    assert panel.sent[3]['da'] == {'': '', 'of': 0, 'nm': 20, 'ft': 0}

    # Only the panel's own script was read, never a path outside it
    assert [c[0][0] for c in mock_get.call_args_list] == [
        'http://nx596/uc331/v_uc331_0.226/scripts/controllers/main.js']

    # The progress bar was filled
    assert progress.update.call_count == 5


@mock.patch('requests.Session.get', side_effect=_script)
def test_uc331_debug_dump_folder(mock_get, panel, tmpdir):
    """A dump to a folder keeps each script in its own folder."""
    uobj = _login(panel)
    path = str(tmpdir.join('panel'))
    assert uobj.debug_dump(path=path) is None
    assert os.path.isfile(os.path.join(path, 'areas.msgpack'))
    assert os.path.isfile(os.path.join(
        path, 'uc331', 'v_uc331_0.226', 'scripts', 'controllers',
        'main.js'))


@mock.patch('requests.Session.get', return_value=_resp(
    b'', requests.codes.not_found))
def test_uc331_debug_dump_unreadable_panel(mock_get, panel, tmpdir):
    """A panel whose replies can't be read is still dumped."""
    # Every read gets something that isn't MessagePack, and the event
    # history isn't answered at all
    panel.once[0] = [_resp(b'\xc1'), _resp(b'\xc1')]
    panel.once[20] = [_resp(b'', requests.codes.server_error)]
    uobj = UltraSync(host='nx596', user='hass', pin='5150')

    path = str(tmpdir.join('panel'))
    assert uobj.debug_dump(path=path, compress=True) is None

    with ZipFile('{}.zip'.format(path)) as myzip:
        names = sorted(
            os.path.relpath(n, 'panel') for n in myzip.namelist())

    # The unreadable reply is kept raw, and the missing one is left out
    assert names == [
        'areas.msgpack', 'login.cgi.htm', 'session_poll.json',
        'session_poll.msgpack', 'zones.json', 'zones.msgpack']


def test_uc331_debug_dump_needs_a_session(tmpdir):
    """No dump is made when the panel can't be logged in to."""
    with mock.patch('requests.Session.post',
                    return_value=_resp(b'<html>Sign in</html>')):
        uobj = UltraSync(host='nx596', user='hass', pin='5150')
        assert uobj.debug_dump(path=str(tmpdir.join('panel'))) is False


@mock.patch('requests.Session.get')
def test_uc331_no_version_or_pin(mock_get, panel, tmpdir):
    """A login page with no version, and a dump with no PIN, still work."""
    page = "<script>setNamePin('hass','','{}',4,'0','2','0');</script>"
    panel_post = requests.Session.post.side_effect

    def no_version(url, data=None, **kwargs):
        # Answer the login with a page that names no web page version
        if url.endswith('/login.cgi'):
            return _resp(page.format(SESSION).encode('utf-8'))
        return panel_post(url, data=data, **kwargs)

    with mock.patch('requests.Session.post', side_effect=no_version):
        uobj = UltraSync(host='nx596', user='hass', pin='5150')
        assert uobj.login() is True
        assert uobj.version == '0.000'

        # With no PIN there is nothing to take out of the page
        path = str(tmpdir.join('panel'))
        with mock.patch.object(
                UltraSync, 'pin', new_callable=mock.PropertyMock,
                return_value=''):
            assert uobj.debug_dump(path=path, compress=True) is None

    with ZipFile('{}.zip'.format(path)) as myzip:
        assert myzip.read('panel/login.cgi.htm').decode('utf-8') == \
            page.format(SESSION)

    # The page loads no scripts, so none were read
    assert mock_get.call_count == 0
