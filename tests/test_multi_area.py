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
from os.path import join
from os.path import dirname
from unittest import mock

import pytest
import requests

from ultrasync import UltraSync
from ultrasync.common import NX595EVendor

# Disable logging for a cleaner testing output
import logging
logging.disable(logging.CRITICAL)

# Real two-area captures
COMNAV_VAR_DIR = join(
    dirname(__file__), 'var', NX595EVendor.COMNAV, '0.108-zone-test')
XGEN_VAR_DIR = join(dirname(__file__), 'var', NX595EVendor.XGEN, 'general')

# A ComNav sequence reply where only the area counter has moved
COMNAV_AREA_SEQ = b'<response><areas>71</areas>' \
    b'<zones>201,0,0,225,2,16,0,0,1,0,0,8,0,0</zones></response>'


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


def _comnav(mock_post):
    """Return a logged in two-area ComNav panel."""
    mock_post.side_effect = (
        _resp(path=join(COMNAV_VAR_DIR, 'area.htm')),
        _resp(path=join(COMNAV_VAR_DIR, 'zones.htm')),
        _resp(),
        _resp(path=join(COMNAV_VAR_DIR, 'history.htm')),
    )
    uobj = UltraSync()
    assert uobj.login() is True
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    return uobj


def _comnav_status(old, new):
    """Return the captured ComNav area status with one value replaced."""
    status = _resp(path=join(COMNAV_VAR_DIR, 'status.xml'))
    status.content = status.content.replace(old, new)
    return status


@mock.patch('requests.Session.post')
def test_comnav_second_area_updates(mock_post):
    """Changes reported for a ComNav panel's second area are applied."""
    uobj = _comnav(mock_post)

    # Area 2 opens a zone: "Ready" goes from both areas (3) to Area 1 (1)
    mock_post.side_effect = (
        _resp(COMNAV_AREA_SEQ),
        _comnav_status(b'<stat2>3</stat2>', b'<stat2>1</stat2>'))
    assert uobj.details(max_age_sec=0)
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Not Ready'


@mock.patch('requests.Session.post')
def test_comnav_second_area_armed(mock_post):
    """A ComNav panel's second area reports being armed away."""
    uobj = _comnav(mock_post)

    # Area 2 is armed away: the "Armed Away" value gains Area 2's bit (2)
    mock_post.side_effect = (
        _resp(COMNAV_AREA_SEQ),
        _comnav_status(b'<stat0>0</stat0>', b'<stat0>2</stat0>'))
    assert uobj.details(max_age_sec=0)
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[0]['arm_state'] == 'disarm'
    assert uobj.areas[1]['status'] == 'Armed Away'
    assert uobj.areas[1]['arm_state'] == 'away'


@mock.patch('requests.Session.post')
def test_xgen_second_area_updates(mock_post):
    """Changes reported for an xGen panel's second area are applied."""
    mock_post.side_effect = (
        _resp(path=join(XGEN_VAR_DIR, 'area.htm')),
        _resp(path=join(XGEN_VAR_DIR, 'zones.htm')),
    )
    uobj = UltraSync()
    assert uobj.login() is True
    assert uobj.areas[1]['status'] == 'Ready'

    # The captured sequence moves a zone counter and the area counter.
    # In the area reply, Area 2 opens a zone (Ready byte 03 -> 01).
    status = _resp(path=join(XGEN_VAR_DIR, 'status.json'))
    status.content = status.content.replace(
        b'"bankstates":"03', b'"bankstates":"01')
    mock_post.side_effect = (
        _resp(path=join(XGEN_VAR_DIR, 'seq.json')),
        _resp(path=join(XGEN_VAR_DIR, 'zstate.json')),
        status)
    assert uobj.details(max_age_sec=0)
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Not Ready'


@mock.patch('requests.Session.post')
def test_area_bank_groups(mock_post):
    """An area bank update only touches the 8 areas in that bank."""
    uobj = _comnav(mock_post)
    area2_state = uobj.areas[1]['bank_state']

    # Bank 1 covers areas 9 to 16, which this panel doesn't have
    uobj._store_area_bank_state(1, [255] * 17)
    assert uobj.areas[1]['bank_state'] == area2_state

    # Area 1 unused on the panel: an update for bank 0 still works
    del uobj.areas[0]
    uobj._store_area_bank_state(0, [0] * 17)
    assert uobj.areas[1]['bank_state'] == [0] * 17


@mock.patch('requests.Session.post')
def test_xgen_more_than_8_areas(mock_post):
    """Areas 9 and up read and follow their own area bank."""
    # Areas 1, 2, 9 and 10 in use.  Bank 1 (areas 9-16) only has Area 10
    # ready (02), and its sequence counter starts at 5.
    area = _resp(path=join(XGEN_VAR_DIR, 'area.htm'))
    area.content = area.content.replace(
        b'["Area 1","Area 2"]',
        b'["Area 1","Area 2","!","!","!","!","!","!","Area 9","Area 10"]'
    ).replace(b'areaSequence = [126]', b'areaSequence = [126,5]').replace(
        b'areaStatus = ["03', b'areaStatus = ["03' + b'0' * 78 + b'","02')
    mock_post.side_effect = (
        area, _resp(path=join(XGEN_VAR_DIR, 'zones.htm')))

    uobj = UltraSync()
    assert uobj.login() is True
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    assert uobj.areas[8]['status'] == 'Not Ready'
    assert uobj.areas[9]['status'] == 'Ready'

    # Only bank 1's counter moves; Area 9 is now ready too (03)
    seq = _resp(path=join(XGEN_VAR_DIR, 'seq.json'))
    seq.content = seq.content.replace(
        b'"area":[127]', b'"area":[126,6]').replace(
        b'"zone":[57,', b'"zone":[56,')
    status = _resp(path=join(XGEN_VAR_DIR, 'status.json'))
    status.content = status.content.replace(b'"abank":0', b'"abank":1')
    mock_post.side_effect = (seq, status)
    assert uobj.details(max_age_sec=0)
    assert mock_post.call_args_list[-1][1]['data']['arsel'] == 1

    # Areas 1 and 2 keep their own bank's state
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    assert uobj.areas[8]['status'] == 'Ready'
    assert uobj.areas[9]['status'] == 'Ready'


@mock.patch('requests.Session.post')
def test_comnav_more_than_8_areas(mock_post):
    """ComNav areas 9 and up read the second group of 17 values."""
    # Areas 1, 2, 9 and 10 in use.  In the second group only Area 10 is
    # ready (value 2 in the "Ready" position).
    second_group = b',0,0,2,0,0,0,0,0,0,0,0,0,0,0,0,0,0'
    area = _resp(path=join(COMNAV_VAR_DIR, 'area.htm'))
    area.content = area.content.replace(
        b'"%21","%21","%21","%21","%21");',
        b'"%21","%21","%21","%21","%21","%21","AREA%209","AREA%2010");'
    ).replace(
        b'new Array(0,0,3,0,0,0,0,0,0,0,0,0,0,0,0,2,0);',
        b'new Array(0,0,3,0,0,0,0,0,0,0,0,0,0,0,0,2,0' + second_group + b');')
    mock_post.side_effect = (
        area,
        _resp(path=join(COMNAV_VAR_DIR, 'zones.htm')),
        _resp(),
        _resp(path=join(COMNAV_VAR_DIR, 'history.htm')),
    )

    uobj = UltraSync()
    assert uobj.login() is True
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    assert uobj.areas[8]['status'] == 'Not Ready'
    assert uobj.areas[9]['status'] == 'Ready'


@mock.patch('requests.Session.post')
def test_comnav_missing_area_values(mock_post):
    """Areas the panel names but sends no values for don't break login."""
    # Areas 9 and 10 are named, but only the first group's values exist
    area = _resp(path=join(COMNAV_VAR_DIR, 'area.htm'))
    area.content = area.content.replace(
        b'"%21","%21","%21","%21","%21");',
        b'"%21","%21","%21","%21","%21","%21","AREA%209","AREA%2010");')
    mock_post.side_effect = (
        area,
        _resp(path=join(COMNAV_VAR_DIR, 'zones.htm')),
        _resp(),
        _resp(path=join(COMNAV_VAR_DIR, 'history.htm')),
    )

    uobj = UltraSync()
    assert uobj.login() is True
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    assert uobj.areas[8]['bank_state'] == [0] * 17


@pytest.mark.parametrize('faults, stat, priority', (
    # A healthy panel, so the priority follows the area's own state.
    (b'No System Faults', 0, 4),
    (b'No System Faults', 1, 3),
    (b'No System Faults', 2, 5),
    (b'Geen systeemfouten', 2, 5),
    (b'', 2, 5),

    # A real fault ends with a line break, in any language.
    (b'System Low Battery\r\nBattery Test Fail\r\n', 2, 2),
    (b'Box Tamper\nSiren Trouble\n', 0, 2),
    (b'Systeembatterij laag\r\n', 2, 2),

    # An alarm wins over a fault.
    (b'Box Tamper', 4, 1),
))
@mock.patch('requests.Session.post')
def test_comnav_system_faults(mock_post, faults, stat, priority):
    """Only a real system fault changes the priority of an area."""
    uobj = _comnav(mock_post)

    # Set one status on the first area only.
    stats = b''.join(
        '<stat{0}>{1}</stat{0}>'.format(n, int(n == stat)).encode()
        for n in range(17))
    mock_post.side_effect = (_resp(
        b'<response>' + stats + b'<sysflt>' + faults +
        b'</sysflt></response>'),)

    assert uobj._area_status_update(bank=0) is not None
    assert uobj.process_areas() is True
    assert uobj.areas[0]['priority'] == priority


@pytest.mark.parametrize('faults, priority', (
    # The captured page as sent, which says "No System Faults".
    (b'No System Faults', 5),

    # The fault text from the 0.108-burglar-alarm-on capture.
    (b'Box Tamper\r\nSiren Trouble\r\n', 2),
))
@mock.patch('requests.Session.post')
def test_comnav_system_faults_capture(mock_post, faults, priority):
    """A captured ComNav status poll gives a fault priority only for faults."""
    uobj = _comnav(mock_post)

    # Both areas are Ready, so only the fault text decides the priority.
    mock_post.side_effect = (
        _resp(COMNAV_AREA_SEQ),
        _comnav_status(b'No System Faults', faults))
    assert uobj.details(max_age_sec=0)
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[0]['priority'] == priority
    assert uobj.areas[1]['status'] == 'Ready'
    assert uobj.areas[1]['priority'] == priority


def _two_area_login(vendor_dir, first_name):
    """Return a logged in single-area capture with Area 2 added, both ready."""
    var_dir = join(dirname(__file__), 'var', *vendor_dir.split('/'))
    area = _resp(path=join(var_dir, 'area.htm'))
    area.content = re.sub(
        rb'areaStatus = \["0[0-9]', b'areaStatus = ["03', area.content
    ).replace(
        'areaNames = ["{}","%21",'.format(first_name).encode(),
        'areaNames = ["{}","Area%202",'.format(first_name).encode())

    with mock.patch('requests.Session.post', side_effect=(
            area, _resp(path=join(var_dir, 'zones.htm')))):
        uobj = UltraSync()
        assert uobj.login() is True

    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'
    return uobj, var_dir


@pytest.mark.parametrize('vendor_dir,first_name', (
    ('zerowire/general', ''),
    ('xgen8/nxg8zbo', 'Area%201'),
))
@mock.patch('requests.Session.post')
def test_second_area_updates(mock_post, vendor_dir, first_name):
    """ZeroWire and xGen8 panels apply changes to their second area."""
    uobj, var_dir = _two_area_login(vendor_dir, first_name)

    # The captured sequence moves a zone counter and the area counter.
    # In the area reply only Area 1 is ready (01), so Area 2 is not.
    status = _resp(path=join(var_dir, 'status.json'))
    status.content = re.sub(
        rb'"bankstates":"0[0-9]', b'"bankstates":"01', status.content)
    mock_post.side_effect = (
        _resp(path=join(var_dir, 'seq.json')),
        _resp(path=join(var_dir, 'zstate.json')),
        status)
    assert uobj.details(max_age_sec=0)
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Not Ready'


@pytest.mark.parametrize('vendor_dir,first_name', (
    ('zerowire/general', ''),
    ('xgen/general', 'Area 1'),
    ('xgen8/nxg8zbo', 'Area%201'),
))
def test_missing_area_bank_string(vendor_dir, first_name):
    """Areas 9 and up without a bank string start neutral, not copied."""
    # Areas 1, 2, 9 and 10 are named, but only bank 0's string is sent,
    # with Areas 1 and 2 ready (03)
    var_dir = join(dirname(__file__), 'var', *vendor_dir.split('/'))
    area = _resp(path=join(var_dir, 'area.htm'))
    area.content = re.sub(
        rb'areaStatus = \["0[0-9]', b'areaStatus = ["03', area.content)
    area.content = re.sub(
        rb'areaNames = \[[^\]]*\]',
        'areaNames = ["{}","Area%202","!","!","!","!","!","!",'
        '"Area%209","Area%2010"]'.format(first_name).encode(),
        area.content)

    with mock.patch('requests.Session.post', side_effect=(
            area, _resp(path=join(var_dir, 'zones.htm')))):
        uobj = UltraSync()
        assert uobj.login() is True

    # Areas 1 and 2 keep their real state
    assert uobj.areas[0]['status'] == 'Ready'
    assert uobj.areas[1]['status'] == 'Ready'

    # Areas 9 and 10 have nothing set, instead of mirroring Areas 1 and 2
    for area_no in (8, 9):
        assert uobj.areas[area_no]['bank_state'] == '0' * 80
        assert uobj.areas[area_no]['status'] == 'Not Ready'
        assert uobj.areas[area_no]['arm_state'] == 'disarm'


@pytest.mark.parametrize('stat0', (b'<stat0/>', b'<stat0>abc</stat0>'))
@mock.patch('requests.Session.post')
def test_comnav_bad_status_values(mock_post, stat0):
    """Empty or non-numeric ComNav status values leave the areas as is."""
    uobj = _comnav(mock_post)
    before = {no: dict(area) for no, area in uobj.areas.items()}

    mock_post.side_effect = (
        _resp(COMNAV_AREA_SEQ),
        _comnav_status(b'<stat0>0</stat0>', stat0))
    assert uobj.details(max_age_sec=0)
    assert {no: area['bank_state'] for no, area in uobj.areas.items()} == \
        {no: area['bank_state'] for no, area in before.items()}


@pytest.mark.parametrize('stat, status', (
    (10, 'Sensor Bypass'),
    (11, 'Sensor Trouble'),
    (12, 'Sensor Tamper'),
    (13, 'Sensor Low Battery'),
    (14, 'Sensor Supervision'),
))
@mock.patch('requests.Session.post')
def test_comnav_sensor_status(mock_post, stat, status):
    """A problem with a sensor is reported as plain text."""
    uobj = _comnav(mock_post)

    # Set the status on the first area only (a value of 1 is its bit)
    bank_state = [0] * 17
    bank_state[stat] = 1
    uobj._store_area_bank_state(0, bank_state)
    assert uobj.process_areas() is True
    assert uobj.areas[0]['status'] == status

    # A bypass ranks below a sensor problem
    assert uobj.areas[0]['priority'] == (3 if stat == 10 else 2)


@pytest.mark.parametrize('offset, status', (
    (64, 'Sensor Bypass'),
    (66, 'Sensor Trouble'),
    (68, 'Sensor Tamper'),
    (70, 'Sensor Low Battery'),
    (72, 'Sensor Supervision'),
))
@pytest.mark.parametrize('vendor_dir', (
    'zerowire/general',
    'xgen/general',
    'xgen8/nxg8zbo',
))
def test_sensor_status(vendor_dir, offset, status):
    """ZeroWire, xGen and xGen8 report a sensor problem as plain text."""
    var_dir = join(dirname(__file__), 'var', *vendor_dir.split('/'))
    with mock.patch('requests.Session.post', side_effect=(
            _resp(path=join(var_dir, 'area.htm')),
            _resp(path=join(var_dir, 'zones.htm')))):
        uobj = UltraSync()
        assert uobj.login() is True

    # Each status is a pair of hex characters at its own offset in the
    # bank string.  Setting it to 01 turns it on for the first area only.
    bank_state = '0' * offset + '01' + '0' * (78 - offset)
    uobj._store_area_bank_state(0, bank_state)
    assert uobj.process_areas() is True
    assert uobj.areas[0]['status'] == status

    # A bypass ranks below a sensor problem
    assert uobj.areas[0]['priority'] == (3 if offset == 64 else 2)
