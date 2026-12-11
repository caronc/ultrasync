#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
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

import requests
import msgpack
import json
import re
import os
import math
import xml.etree.ElementTree as ET
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile
from datetime import datetime
from datetime import timedelta
from .common import (
    AlarmScene, AreaStatus, CNAreaBank, XGZWAreaBank, ZoneStatus,
    ZoneBank, ALARM_SCENES, AREA_STATES, ZONE_STATES, CNPanelFunction,
    XGZWPanelFunction, NX595EVendor, NX595E_VENDORS,
    AREA_STATUS_PROCESS_PRIORITY, HISTORY_LANGUAGES, UC331Command,
    UC331AreaFunction, UC331ZoneFunction, UC331AreaState, UC331ZoneState,
    UC331_AREA_STATUS, UC331_ZONE_STATUS)
from .config import UltraSyncConfig
from urllib.parse import unquote
from .logger import logger


class HubResponseType(object):
    """
    A simple object for the handling of all query response types
    """
    # For the handling of just straight HTML files mostly
    # no changes are made to the response object
    RAW = 'raw'

    # JSON requests are used by the Interlogix ZeroWire Hub
    JSON = 'json'

    # XML requests are used by the ComNav Hub
    XML = 'xml'


class UltraSync(UltraSyncConfig):
    """
    A wrapper to the UltraSync Alarm Panel
    """

    # Tracks our Maximum Sequence Count
    max_sequence_count = 12

    # The number of area slots we always prepare (one area bank).  Panels
    # that report more areas than this are still read in full.
    max_area_count = 8

    panel_encoding = 'utf-8'

    # Requests timeout needs to be high as the panel is not always the most
    # responsive
    timeout = (8, 10)

    def __init__(self, *args, **kwargs):
        """
        prepares our UltraSync object
        """

        super(UltraSync, self).__init__(*args, **kwargs)

        # Create our session object
        self.session = requests.Session()

        # Our session id is retrieved after a successful login
        self.session_id = None

        # We need to track the vendor as it greatly impacts how we parse our
        # results
        self.vendor = "Unknown"
        self.version = "0.000"
        self.release = ""

        # User Status codes
        self.__is_master = None
        self.__is_installer = None

        # UltraSync devices include a System Fault (sysflt) keyword in it's
        # status return for older models.  If this value is set, we set it
        # here.
        self.__extra_area_status = []

        # Taken straight out of Interlogix ZeroWire status.js
        self.__xgzw_area_state_byte = [
            6, 4, 0, 16, 20, 18, 22, 8, 10, 12, 64, 66, 68, 70, 72, 14, 56]

        # Our zones get populated after we connect
        self.zones = {}
        self._zbank = None
        self._zsequence = None

        # Virtual bank for tracking individual sensor
        self._zvbank = {}

        # Our areas get populated after we connect
        self.areas = {}
        self._asequence = None

        # Our history gets populated after we connect
        self.history_data = {}

        # Our output controls get populated after we connect
        self.outputs = {}

        # Track the time our information was polled from our panel
        self.__updated = None

        # Track the Panel URL path
        self.__panel_url_path = None

        # The page an NX-596 (UC331) panel sent back at login, kept for
        # debug dumps
        self.__uc331_login_page = None

    def login(self):
        """
        Performs login to UltraSync (which then redirects to area.htm)

        """
        # Our initialiation
        self.session_id = None
        self.__updated = None

        payload = {
            'lgname': self.user,
            'lgpin': self.pin,
        }

        logger.info('Authenticating to {}'.format(self.host))
        response = self.__get(
            '/login.cgi', payload=payload,
            rtype=HubResponseType.RAW, auth_on_fail=False)
        if not response:
            logger.error('Failed to authenticate to {}'.format(self.host))
            return False

        #
        # Get our Session Identifier
        #
        # It looks like this in the login.cgi response:
        #  function getSession(){return "A2D6C62695D705D8";}
        match = re.search(
            r'function getSession\(\)[^"]+"(?P<session>[^"]+)".*',
            response, re.M)
        if not match:
            # The NX-596 (UC331) has a newer web page.  Its login reply
            # hands the session over in a setNamePin() call instead, which
            # the other panels never send.
            session = UltraSync._uc331_session_id(response)
            if session:
                return self._uc331_login(response, session)

            # No match and/or bad login
            logger.error('Failed to authenticate to {}'.format(self.host))
            return False

        # Store our session
        self.session_id = match.group('session')

        #
        # Get our Panel URL Path
        #
        # It is parsed from a reference like
        #   script src="/v_ZW_03.02-C/status.js"
        #                     ^
        #                     |

        # However, XGen8 use:
        #   - /javascript
        #   - /xGen __ Secure Network_file
        #
        match = re.search(
            r'script src="(?P<path>/(v_(?P<vendor>[^_]+)'
            r'_0?(?P<version>[0-9]\.[0-9.]*)(-(?P<release>[^/]+))?'
            r'|(?P<xgen8>(xGen __ Secure Network_files|javascript)))).*',
            response, re.M)
        if not match:
            # No match and/or bad login.  If the panel type was never
            # found, the session can't be used, so drop it.  The next call
            # then logs in again instead of using a half-set-up panel.
            if self.vendor not in NX595E_VENDORS:
                self.session_id = None

            return False

        # Store our path
        self.__panel_url_path = match.group('path')

        if match.group('xgen8'):
            self.vendor = NX595EVendor.XGEN8
            self.version = '8.000'
            self.release = '0'

        # Determine our Vendor and Version information
        elif match.group('vendor') == 'ZW':
            self.vendor = NX595EVendor.ZEROWIRE
            self.version = match.group('version')
            self.release = match.group('release')

        elif match.group('vendor') == 'CN':
            self.vendor = NX595EVendor.COMNAV
            self.version = match.group('version')
            self.release = match.group('release')

        elif match.group('vendor') == 'XG':
            self.vendor = NX595EVendor.XGEN
            self.version = match.group('version')
            self.release = match.group('release')

        else:
            logger.error(
                'Unsupported vendor {}'.format(match.group('vendor')))

            # A panel type this library can't talk to keeps no session, so
            # no later call can send it another panel type's requests
            if self.vendor not in NX595E_VENDORS:
                self.session_id = None

            return False

        logger.debug('Detected {} NX-595E, Web Interface v{}-{}'.format(
            self.vendor,
            self.version,
            self.release,
        ))

        if not self._areas(response=response) or not self._zones():
            # No match and/or bad login
            logger.error('Failed to authenticate to {}'.format(self.host))
            return False

        # Prepare output control and history (if supported)
        self.output_control()
        self.history()

        # Update our time reference
        self.__updated = datetime.now()

        # We're good
        return True if self.session_id else False

    def logout(self):
        """
        Performs login to UltraSync

        """
        if not self.session_id:
            # We're done
            return True

        logger.info('Graceful log off from {}'.format(self.host))

        if self.vendor == NX595EVendor.UC331:
            # NX-596 panels end a session with their own logout request.
            # It is sent once and never logs in again.
            request = self._uc331_post(UC331Command.LOGOUT)
            self.session_id = None

            # The panel answers a logout with a redirect (a 301) to its
            # login page.  A 404 means the panel had already forgotten the
            # session.
            if request is None or not (
                    request.status_code in (
                        requests.codes.ok, requests.codes.not_found) or
                    300 <= request.status_code < 400):
                logger.warning('Failed to log off from {}'.format(self.host))
                return False

            return True

        # The panel needs to be told which session is ending
        payload = {
            'sess': self.session_id,
        }

        # Reset our variables reguardless if we're successfully able to log
        # out or not
        self.session_id = None

        # Prepare our headers the same way the panel's own page would
        headers = {
            'Referer': 'http://{}/login.htm'.format(self.host),
            'User-Agent': self.user_agent
        }

        # Perform a logout.  This is sent directly (not through __get) so a
        # failure can never log us back in and open yet another session.
        try:
            request = self.session.post(
                '{}/logout.cgi'.format(self.url), data=payload,
                auth=self.auth, headers=headers, verify=self.verify,
                timeout=self.timeout, allow_redirects=False)

        except requests.exceptions.RequestException as e:
            # The session will simply expire on the panel by itself
            logger.warning('Failed to log off from {}'.format(self.host))
            logger.debug('Log off exception: {}'.format(e))
            return False

        # The panel either answers or sends us back to its login page
        if request.status_code not in (
                requests.codes.ok, requests.codes.found):
            logger.warning('Failed to log off from {}'.format(self.host))
            return False

        return True

    def debug_dump(self, path=None, mode=0o755, full=False, compress=False,
                   progress=None):
        """
        Useful for checking for differences in alarm readings over time.

        if a progress object is passed in, the 'update()' function within the
        passed in object relative to a ratio of 100%
        """
        if path is None:
            path = datetime.now().strftime('%Y%m%d%H%M%S.ultrasync-dump')

        # Begin capturing data.  An NX-596 (UC331) panel whose replies could
        # not be read is still dumped, since the dump is how that gets fixed.
        if not self.session_id and not self.login() and not (
                self.vendor == NX595EVendor.UC331 and self.session_id):
            return False

        logger.info('Performing a debug dump to: {}'.format(path))

        if self.vendor == NX595EVendor.UC331:
            # NX-596 panels have none of the classic pages below
            self._uc331_debug_dump(path, mode=mode, compress=compress,
                                   progress=progress)
            return

        urls = {
            # Area URL
            'area.htm': {
                'path': '/user/area.htm',
            },

            # Zones URL
            'zones.htm': {
                'path': '/user/zones.htm',
            },

            # History URL
            'history.htm': {
                'path': '/user/history.htm',
            },

            # Output Control URL
            'outputs.htm': {
                'path': '/user/outputs.htm',
            },

            # Config Main Screen
            'config2.htm': {
                'path': '/muser/config2.htm',
            },

            # Additional useful queries
            'master.js': {
                'path': '{}/master.js'.format(self.__panel_url_path),
                'method': 'GET'
            },
            'status.js': {
                'path': '{}/status.js'.format(self.__panel_url_path),
                'method': 'GET'
            },
        }

        if self.vendor in (NX595EVendor.ZEROWIRE, NX595EVendor.XGEN,
                           NX595EVendor.XGEN8):

            urls.update({
                # Used to acquire sequence
                'seq.json': {
                    'path': '/user/seq.json',
                },

                'zwave.js': {
                    'path': '{}/zwave.js'.format(self.__panel_url_path),
                    'method': 'GET'
                },

                # Room URL
                'rooms.htm': {
                    'path': '/user/rooms.htm',
                },

                'connect.xml': {
                    'path': '/protect/randmenu.xml',
                    'payload': {
                        'sess': self.session_id,
                        'item': 1,
                        'minc': 'protect/connect.xml'
                    },
                },
            })

            # status.json - All Areas
            urls.update({'status.{}.json'.format(no + 1): {
                'path': '/user/status.json',
                'payload': {
                    'sess': self.session_id,
                    'arsel': no,
                }} for no in range(0, 4)})

            # Scene Captures
            urls.update({'scenes.{}.xml'.format(no + 1): {
                'path': '/protect/randmenu.xml',
                'payload': {
                    'sess': self.session_id,
                    'item': no + 1,
                    'minc': 'protect/scenes.xml'
                }} for no in range(0, 16 if full else 1)})

            # Sensor Captures
            urls.update({'sensor.{}.xml'.format(no + 1): {
                'path': '/protect/randmenu.xml',
                'payload': {
                    'sess': self.session_id,
                    'item': no + 1,
                    'minc': 'protect/sensor.xml'
                }} for no in range(0, 16 if full else 1)})

            # Area Captures
            urls.update({'area.{}.xml'.format(no + 1): {
                'path': '/protect/randmenu.xml',
                'payload': {
                    'sess': self.session_id,
                    'item': no + 1,
                    'minc': 'protect/area.xml'
                }} for no in range(0, 4 if full else 1)})

            if self.vendor in (NX595EVendor.XGEN, NX595EVendor.XGEN8):
                # The Advanced (installer) page and the script that runs
                # its menus.  Only installer users can open them, so a
                # refused page is skipped instead of logging in again.
                urls.update({
                    'config1.htm': {
                        'path': '/protect/config1.htm',
                        'auth_on_fail': False,
                    },
                    'config.js': {
                        'path': '{}/config.js'.format(self.__panel_url_path),
                        'method': 'GET',
                        'auth_on_fail': False,
                    },
                })

                # These panels have no Output Control page, so asking for
                # it only shows an error during the dump.
                del urls['outputs.htm']

            # zstate.json - All Zones
            urls.update({'zstate.{}.json'.format(no + 1): {
                'path': '/user/zstate.json',
                'payload': {
                    'sess': self.session_id,
                    'state': no,
                }} for no in range(0, 16 if full else 4)})

            # Grab our language file
            urls.update({
                'lang_engau.js': {
                    'path': '{}/eng_us.js'.format(
                        self.__panel_url_path),
                },
            })

        elif self.vendor == NX595EVendor.COMNAV:

            urls.update({
                # Used to acquire sequence
                'seq.xml': {
                    'path': '/user/seq.xml',
                },
            })

            # status.xml - All Areas
            urls.update({'status.{}.xml'.format(no + 1): {
                'path': '/user/status.xml',
                'payload': {
                    'sess': self.session_id,
                    'arsel': no,
                }} for no in range(0, 4 if full else 1)})

            # zstate.xml - All Zones
            urls.update({'zstate.{}.xml'.format(no + 1): {
                'path': '/user/zstate.xml',
                'payload': {
                    'sess': self.session_id,
                    'state': no,
                }} for no in range(
                    0, UltraSync.max_sequence_count if full else 4)})

            if float(self.version) > 0.106:
                # Grab our language file
                urls.update({
                    'lang_engau.js': {
                        'path': '{}/lang_engau.js'.format(
                            self.__panel_url_path),
                    },
                })

        # More pages, each only on the panels whose own menu or scripts use
        # it.  A page the panel or this user can't open is skipped without
        # logging in again.  Pages holding PINs, access cards, contact
        # details or network settings are left out on purpose.
        extra = {}
        if self.vendor in (NX595EVendor.XGEN, NX595EVendor.XGEN8):
            # The newest history events, as the History page reads them
            extra['events.json'] = {
                'path': '/user/api/events.cgi',
                'payload': {
                    'sess': self.session_id,
                    'count': 10,
                    'start': 65535,
                    'type': 0,
                },
            }

        if self.vendor == NX595EVendor.XGEN8:
            # Access control doors and their live state
            extra['doors.htm'] = {'path': '/user/doors.htm'}
            extra['dstate.json'] = {'path': '/user/dstate.json'}

        elif self.vendor == NX595EVendor.COMNAV:
            # The newest history event (65535 asks for the most recent)
            extra['history.xml'] = {
                'path': '/user/history.xml',
                'payload': {
                    'sess': self.session_id,
                    'event': 65535,
                },
            }

            # The installer's Features, Outputs and Name Editor pages
            extra['config1.htm'] = {'path': '/protect/config1.htm'}
            extra['config7.htm'] = {'path': '/protect/config7.htm'}
            extra['textnames.htm'] = {'path': '/muser/textnames.htm'}

        for kwargs in extra.values():
            kwargs['auth_on_fail'] = False

        urls.update(extra)

        # The pages to capture.  Each saved page adds the scripts it loads
        # (such as the language file) to the end of this list.
        pages = list(urls.items())

        progress_ratio = 100.0 / len(urls)
        progress_track = 0.0

        if compress:
            with ZipFile('{}.zip'.format(path), 'w') as myzip:
                for to_file, kwargs in pages:
                    response = self.__get(rtype=HubResponseType.RAW, **kwargs)
                    if not response:
                        continue

                    # Queue up any scripts this page loads
                    UltraSync._dump_scripts(response, pages)
                    logger.debug('Adding {} ({} bytes) to {}'.format(
                        to_file, len(response),
                        '{}.zip'.format(os.path.basename(path))))
                    myzip.writestr(
                        os.path.join(
                            os.path.basename(path), to_file), response)

                    # Scripts found along the way are not counted in the
                    # progress bar, so it can never run past 100%
                    if progress and to_file in urls:
                        progress.update(progress_ratio)
                        progress_track += progress_ratio

        else:
            # Create our dump directory once; every captured page goes in it
            os.makedirs(path, mode=mode, exist_ok=True)

            for to_file, kwargs in pages:
                response = self.__get(rtype=HubResponseType.RAW, **kwargs)
                if not response:
                    continue

                # Queue up any scripts this page loads
                UltraSync._dump_scripts(response, pages)

                with open(os.path.join(path, to_file), 'w',
                          encoding=self.panel_encoding) as fp:
                    # Write our content to disk
                    logger.debug(
                        'Writing {} bytes to {}'.format(
                            len(response), to_file))

                    fp.write(response)

                    # Scripts found along the way are not counted in the
                    # progress bar, so it can never run past 100%
                    if progress and to_file in urls:
                        progress.update(progress_ratio)
                        progress_track += progress_ratio

        if progress:
            # Fill whatever is left of the progress bar
            progress.update(100.001 - progress_track)

        return

    @staticmethod
    def _dump_scripts(response, pages):
        """Add each script a captured page loads to the dump's page list."""
        # Paths and file names already listed are skipped, so nothing is
        # read twice and no saved file is replaced
        paths = [kwargs['path'] for _, kwargs in pages]
        names = [name for name, _ in pages]

        for script in re.findall(r'script src="(/[^"]+\.js)"', response):
            name = os.path.basename(script)
            if script in paths or name in names:
                continue

            pages.append((name, {
                'path': script,
                'method': 'GET',
                'auth_on_fail': False,
            }))
            paths.append(script)
            names.append(name)

    def set(self, area=1, state=AlarmScene.DISARMED):
        """
        This will be removed; it is only present for backwards compatibility

        """
        logger.deprecate(
            'set() is being depricated and replaced with set_alarm()')
        return self.set_alarm(areas=area, state=state)

    def set_alarm(self, areas=None, state=AlarmScene.DISARMED):
        """
        Sets Alarm

        """
        if not self.session_id and not self.login():
            return False

        if state not in ALARM_SCENES:
            logger.error(
                '{} is not valid alarm state'.format(state))
            return False

        if not areas:
            # Load all of our detected areas
            areas = [int(a) + 1 for a in self.areas.keys()]

        elif not isinstance(areas, (list, tuple, set)):
            # Ensure we're working with a set
            areas = [areas]

        # A boolean for tracking any errors
        has_error = False

        for area in areas:
            if not isinstance(area, int):
                try:
                    # Do our best to accomodate this situation
                    area = int(area)

                except (TypeError, ValueError):
                    logger.error(
                        'An invalid Area ({}) was specified.'.format(area))
                    has_error = True
                    continue

            if (area - 1) not in self.areas:
                logger.error(
                    'Area {} does not exist'.format(area))
                has_error = True
                continue

            # Start our payload off with our session identifier
            payload = {
                'sess': self.session_id,
            }

            if self.vendor in (NX595EVendor.ZEROWIRE, NX595EVendor.XGEN,
                               NX595EVendor.XGEN8):
                payload.update({
                    'start': int(math.floor((area - 1) / 8)),
                    'mask': 1 << (area - 1) % 8,
                })

                if state == AlarmScene.STAY:
                    payload.update({
                        'fnum': XGZWPanelFunction.AREA_STAY,
                    })

                elif state == AlarmScene.AWAY:
                    payload.update({
                        'fnum': XGZWPanelFunction.AREA_AWAY,
                    })

                elif state == AlarmScene.DISARMED:
                    payload.update({
                        'fnum': XGZWPanelFunction.AREA_DISARM,
                    })

                else:
                    # Fire, medical and panic have no known function number
                    # on these panels.  Refuse them, because sending the
                    # disarm function instead would disarm the area.
                    logger.error(
                        '{} is not supported on {} panels'.format(
                            state, self.vendor))
                    has_error = True
                    continue

                rtype = HubResponseType.JSON

            elif self.vendor == NX595EVendor.COMNAV:

                payload.update({
                    'comm': 80,
                    'data0': 2,
                    'data1': 1 << (area - 1) % 8,
                })

                if state == AlarmScene.STAY:
                    payload.update({
                        'data2': CNPanelFunction.AREA_STAY,
                    })

                elif state == AlarmScene.AWAY:
                    payload.update({
                        'data2': CNPanelFunction.AREA_AWAY,
                    })

                elif state == AlarmScene.FIRE:
                    payload.update({
                        'data2': CNPanelFunction.AREA_FIRE,
                    })

                elif state == AlarmScene.MEDICAL:
                    payload.update({
                        'data2': CNPanelFunction.AREA_MEDICAL,
                    })

                elif state == AlarmScene.PANIC:
                    payload.update({
                        'data2': CNPanelFunction.AREA_PANIC,
                    })

                elif state == AlarmScene.DISARMED:
                    payload.update({
                        'data2': CNPanelFunction.AREA_DISARM,
                    })

                else:
                    # A scene with no ComNav command of its own is refused,
                    # so it can never be sent as a disarm by mistake.
                    logger.error(
                        '{} is not supported on {} panels'.format(
                            state, self.vendor))
                    has_error = True
                    continue

                rtype = HubResponseType.XML

            elif self.vendor == NX595EVendor.UC331:
                # NX-596 panels pick areas with a bit mask that only covers
                # areas 1 to 8 (the panel's own page lists no more)
                if area > 8:
                    logger.error(
                        'Area {} can not be set on {} panels'.format(
                            area, self.vendor))
                    has_error = True
                    continue

                if state == AlarmScene.STAY:
                    function = UC331AreaFunction.STAY

                elif state == AlarmScene.AWAY:
                    function = UC331AreaFunction.AWAY

                elif state == AlarmScene.DISARMED:
                    function = UC331AreaFunction.DISARM

                else:
                    # Fire, medical and panic have no known command on
                    # these panels, so they are refused
                    logger.error(
                        '{} is not supported on {} panels'.format(
                            state, self.vendor))
                    has_error = True
                    continue

                # The panel's own page never arms an area again in the mode
                # it is already armed in, so neither do we
                if state != AlarmScene.DISARMED and \
                        self.areas[area - 1].get('arm_state') == state:
                    logger.info(
                        'Area {} is already set to {}'.format(area, state))
                    continue

                # Sent here instead of through keyfunction.cgi below, and
                # never sent twice
                if self._uc331_request(
                        UC331Command.AREAS_SET,
                        {'id': 1 << (area - 1), 'cmd': function}) is None:
                    logger.info(
                        'Failed to send {} state to Area {}'.format(
                            state, area))
                    has_error = True

                else:
                    logger.info(
                        'Sent {} state to Area {} Successfully'.format(
                            state, area))

                continue

            else:
                # Each panel type uses its own commands.  Send nothing to a
                # panel type this library does not know.
                logger.error(
                    'Alarm scenes not implemented for vendor {}'.format(
                        self.vendor))
                has_error = True
                continue

            # Send our response
            response = self.__get(
                '/user/keyfunction.cgi', rtype=rtype, payload=payload)

            if not response:
                logger.info(
                    'Failed to send {} state to Area {}'.format(state, area))
                has_error = True

            logger.info(
                'Sent {} state to Area {} Successfully'.format(state, area))

        return not has_error

    def set_chime(self, areas=None, state=True):
        """
        Turns the chime on or off for one or more areas

        """
        if not self.session_id and not self.login():
            return False

        if not areas:
            # Load all of our detected areas
            areas = [int(a) + 1 for a in self.areas.keys()]

        elif not isinstance(areas, (list, tuple, set)):
            # Ensure we're working with a set
            areas = [areas]

        # ComNav only offers a chime toggle, so read the panel's current
        # chime state first to know whether a toggle is needed.
        if self.vendor == NX595EVendor.COMNAV and \
                not self.update(max_age_sec=0):
            return False

        # A boolean for tracking any errors
        has_error = False

        for area in areas:
            if not isinstance(area, int):
                try:
                    # Do our best to accomodate this situation
                    area = int(area)

                except (TypeError, ValueError):
                    logger.error(
                        'An invalid Area ({}) was specified.'.format(area))
                    has_error = True
                    continue

            if (area - 1) not in self.areas:
                logger.error(
                    'Area {} does not exist'.format(area))
                has_error = True
                continue

            # Start our payload off with our session identifier
            payload = {
                'sess': self.session_id,
            }

            if self.vendor in (NX595EVendor.ZEROWIRE, NX595EVendor.XGEN,
                               NX595EVendor.XGEN8):
                # These panels have separate chime on and off commands
                payload.update({
                    'start': int(math.floor((area - 1) / 8)),
                    'mask': 1 << (area - 1) % 8,
                    'fnum': XGZWPanelFunction.AREA_CHIME_ON
                    if state else XGZWPanelFunction.AREA_CHIME_OFF,
                })

                rtype = HubResponseType.JSON

            elif self.vendor == NX595EVendor.COMNAV:

                # Nothing to send when the chime is already as requested,
                # since a toggle would turn it the wrong way.
                if self.areas[area - 1]['states']['chime'] == bool(state):
                    logger.info(
                        'Chime is already {} for Area {}'.format(
                            'on' if state else 'off', area))
                    continue

                payload.update({
                    'comm': 80,
                    'data0': 2,
                    'data1': 1 << (area - 1) % 8,
                    'data2': CNPanelFunction.AREA_CHIME_TOGGLE,
                })

                rtype = HubResponseType.XML

            elif self.vendor == NX595EVendor.UC331:
                # NX-596 panels pick areas with a bit mask that only covers
                # areas 1 to 8
                if area > 8:
                    logger.error(
                        'Area {} can not be set on {} panels'.format(
                            area, self.vendor))
                    has_error = True
                    continue

                # These panels have separate chime on and off commands.
                # Sent here instead of through keyfunction.cgi below.
                if self._uc331_request(
                        UC331Command.AREAS_SET,
                        {'id': 1 << (area - 1),
                         'cmd': UC331AreaFunction.CHIME_ON
                         if state else UC331AreaFunction.CHIME_OFF}) is None:
                    logger.info(
                        'Failed to set chime={} for Area {}'.format(
                            state, area))
                    has_error = True

                else:
                    logger.info(
                        'Set chime={} for Area {} Successfully'.format(
                            state, area))

                continue

            else:
                # Each panel type uses its own commands.  Send nothing to a
                # panel type this library does not know.
                logger.error(
                    'Chime not implemented for vendor {}'.format(
                        self.vendor))
                has_error = True
                continue

            # Send our response
            response = self.__get(
                '/user/keyfunction.cgi', rtype=rtype, payload=payload)

            if not response:
                logger.info(
                    'Failed to set chime={} for Area {}'.format(state, area))
                has_error = True

            else:
                logger.info(
                    'Set chime={} for Area {} Successfully'.format(
                        state, area))

        return not has_error

    def set_zone_bypass(self, zone, state=False):
        """
        Sets zone bypass

        """
        if not self.session_id and not self.login():
            return False

        if not isinstance(zone, int) or zone - 1 not in self.zones.keys():
            logger.error(
                '{} is not valid zone'.format(zone))
            return False

        # A boolean for tracking any errors
        has_error = False

        # Start our payload off with our session identifier
        payload = {
            'sess': self.session_id,
        }

        # ZeroWire, xGen and xGen8 share one bypass command.  The xGen
        # panel's own Zones page sends this same cmd 5 from its Bypass
        # button.
        if self.vendor in (
                NX595EVendor.ZEROWIRE, NX595EVendor.XGEN,
                NX595EVendor.XGEN8):
            payload.update({
                'cmd': 5,
                'opt': int(state),
                'zone': zone - 1,
            })

            # Send our response
            response = self.__get(
                '/user/zonefunction.cgi', payload=payload)

        elif self.vendor == NX595EVendor.COMNAV:
            # Call comnav_process_zones to update can_bypass attribute
            self.comnav_process_zones

            # Get the current can_bypass state of the zone
            can_bypass = self.zones[zone - 1]['can_bypass']

            # If the current can_bypass state does not match the desired
            # bypass state, toggle the bypass state
            if can_bypass == state:
                # Start our payload off with our session identifier
                payload = {
                    'sess': self.session_id,
                    'comm': 82,
                    'data0': zone - 1,
                }
            else:
                payload = {}

            # Send our response
            response = self.__get(
                '/user/zonefunction.cgi', payload=payload)

        elif self.vendor == NX595EVendor.UC331:
            # NX-596 panels have separate bypass and unbypass commands, so
            # nothing needs to be read first.  Never sent twice.
            response = self._uc331_request(
                UC331Command.ZONES_SET,
                {'id': zone - 1,
                 'cmd': UC331ZoneFunction.BYPASS
                 if state else UC331ZoneFunction.UNBYPASS}) is not None

        else:   # a panel type we don't know, so never guess a command

            logger.error(
                'Bypass not implemented for vendor {}'.format(self.vendor))
            return False

        if not response:
            logger.info(
                'Failed to set bypass={} for zone {}'.format(state, zone))
            has_error = True

        logger.info(
            'Set bypass={} for zone {} Successfully'.format(state, zone))

        return not has_error

    def update(self, ref=None, max_age_sec=1):
        """
        Updates classmeta information
        """

        if not self.session_id and not self.login():
            return False

        if ref is None:
            ref = datetime.now()

        # Nothing read yet (a login that stopped part way) counts as
        # out of date, the same as asking for fresh values
        if not max_age_sec or self.__updated is None or \
                (self.__updated + timedelta(seconds=max_age_sec)) <= ref:
            # Perform a sequence check; these trigger subsequent
            # checks if required
            if not self._sequence():
                return False

        else:
            # No update required
            return True

        # Update our time reference
        self.__updated = datetime.now()
        return True

    def details(self, max_age_sec=1):
        """
        Arranges the areas, zones, history, and outputs into an easy to manage dictionary
        """
        if not self.update(max_age_sec=max_age_sec):
            return {}

        # Build our response object
        response = {
            'user': {
                'is_installer': self.__is_installer,
                'is_master': self.__is_master,
            },
            'zones': [z for z in self.zones.values()],
            'areas': [a for a in self.areas.values()],
            'outputs': [o for o in self.outputs.values()],
            'history_data': [h for h in self.history_data.values()],
            'date': self.__updated.strftime('%Y-%m-%d %H:%M:%S'),
        }

        return response

    def _areas(self, response=None):
        """
        Arranges the areas into an easier to read dictionary; since the
        login.cgi redirects users to this page by default, we allow users to
        pass a response object.

        the area.htm is rather a heavy set page, if we've already populated our
        area_names object then we can use a ligher query and just use the
        seq.json file to populate the same data.

        """
        logger.info('Retrieving initial Area information.')
        if not response:
            # No response object was specified; we need to query the area.htm
            # page.
            if not self.session_id and not self.login():
                return False

            # Perform our Query
            response = self.__get('/user/area.htm', rtype=HubResponseType.RAW)
            if not response:
                return False

        #
        # Get our Area Sequence
        #

        # Interlogix entries look like:
        #   It looks like this in the area.htm response
        #    var areaSequence = [149,0,0,0,0,0,0,0,0,0,0,0];

        # xGen entries look like:
        #    var areaSequence = [149];

        # ComNav looks like this:
        #  var areaSequence = new Array(104);
        match = re.search(
            r'var areaSequence\s*=\s*'
            r'((new\s+)?Array)?[\[(](?P<sequence>[^\])]+)[\])];.*',
            response, re.M)

        if not match:
            # No match and/or bad login
            return False
        self._asequence = json.loads(
            '[{}]'.format(match.group('sequence')))

        #
        # Get our Area Status (Bank States)
        #

        # Interlogix and XGen entries look like this:
        #  var areaStatus = ["0100000000...000000"];
        #
        # ComNav entries looks like this:
        #  var areaStatus = new Array(0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0);
        #
        # Every chunk of 17 ComNav values is one area bank, which covers a
        # group of 8 areas (one bit per area)
        match = re.search(
            r'var areaStatus\s*=\s*'
            r'((new\s+)?Array)?[\[(](?P<states>[^\])]+)[\])];.*',
            response, re.M)
        if not match:
            # No match and/or bad login
            return False
        bank_states = json.loads('[{}]'.format(match.group('states')))

        #
        # Get our Area Names
        #

        # Interlogix and XGen entries look like this:
        #  var areaNames = ["","%21","%21","%21","%21","%21","%21","%21"];
        #
        # ComNav entries looks like this:
        # It looks like this in the area.htm response:
        #  new Array("","!","!","!","!","!","!","!");
        match = re.search(
            r'var areaNames\s*=\s*'
            r'((new\s+)?Array)?[\[(](?P<area_names>[^\])]+)[\])];.*',
            response, re.M)
        if not match:
            # No match and/or bad login
            return False
        area_names = json.loads('[{}]'.format(match.group('area_names')))

        # Ensure we've defined all of our possible sequences and areas
        self._asequence.extend(
            [0] * (UltraSync.max_sequence_count - len(self._asequence)))
        area_names.extend(['!'] * (UltraSync.max_area_count - len(area_names)))

        def area_bank_state(x):
            # Each group of 8 areas has its own bank state (bank 0 is areas
            # 1 to 8), so panels with more than 8 areas read the right one
            group = math.floor(x / 8)

            if self.vendor == NX595EVendor.COMNAV:
                # ComNav sends 17 values for each group of 8 areas
                state = bank_states[group * 17:(group * 17) + 17]

                # A group the panel sent no values for has nothing set
                return state if len(state) == 17 else [0] * 17

            # The others send one hex string per group of 8 areas.  A group
            # the panel sent no string for has nothing set, the same as
            # ComNav, rather than copying another group's areas.
            return bank_states[group] \
                if group < len(bank_states) else '0' * len(bank_states[0])

        # Store our Areas ('%21' == '!'; these are un-used areas)
        self.areas = \
            {x: {'name': unquote(y).strip()
                 if unquote(y).strip() else 'Area {}'.format(x + 1),
                 'bank': x,
                 'bank_state': area_bank_state(x)}

             for x, y in enumerate(area_names)
             if y != '%21' and y != '!'}

        return self.process_areas()

    def process_areas(self):
        """
        Processes our area information based on what was loaded in our
        configuration
        """
        # Xgen8 and Xgen share the same area processing
        vendor = self.vendor \
            if self.vendor != NX595EVendor.XGEN8 else NX595EVendor.XGEN
        result = getattr(self, '{}_process_areas'.format(vendor))()

        # Add a simple arm mode to each area (away, stay or disarm).  The
        # status text can't be used for this because alarms, delays and
        # "Not Ready" replace it.  The panel's own status.js checks the
        # partial (stay) flag before the armed (away) flag, so we do too.
        for area in self.areas.values():
            states = area.get('states', {})
            area['arm_state'] = AlarmScene.STAY if states.get('partial') \
                else AlarmScene.AWAY if states.get('armed') \
                else AlarmScene.DISARMED

        return result

    def xgen_process_areas(self):
        """
        Process our area information based on current configuration

        Note: this gets called for both XGEN and XGEN8 models

        """
        # The following was reverse-engineered from status.js on the xGen
        # ZeroWire (UltraSync) NX-595E Device

        # from the function updateArea():
        for bank, area in self.areas.items():

            # define our mask
            mask = (1 << (bank % 8))

            # Prepare ourselves a virtual states for reference that can be
            # later indexed by name for readability. Basically in
            # status.js all references are by -> bank[idx:idx + 2];
            #
            # This just translate mappings to that:
            #   0:2 - index 0
            #   2:4 - index 1
            #   4:6 - index 2
            #   ...
            #   78:80 - index 39
            vbank = [int(area['bank_state'][s:s + 2], 16) & mask
                     for s in range(0, 80, 2)]

            # update our vbank to be more like the comnav one containing
            # only 17 entries:
            xg_vbank = [vbank[int(self.__xgzw_area_state_byte[s] / 2)]
                        for s in range(0, len(self.__xgzw_area_state_byte))]

            # Partially Armed State
            st_partial = bool(vbank[XGZWAreaBank.PARTIAL])

            # Armed State
            st_armed = bool(vbank[XGZWAreaBank.ARMED])

            # Exit Mode
            st_exit1 = bool(vbank[XGZWAreaBank.EXIT_MODE01])
            st_exit2 = bool(vbank[XGZWAreaBank.EXIT_MODE02])

            # Chime Set
            st_chime = bool(vbank[XGZWAreaBank.CHIME])

            # Priority, the lower, the higher it is; 6 being the lowest
            priority = 6

            # Now we'll attempt to detect our status
            status = None

            # Our initial index starting point
            idx = -1

            while not status:

                # Increment our working index
                idx += 1

                if idx >= len(AREA_STATES):
                    if self.__extra_area_status:
                        status = \
                            self.__extra_area_status[idx - len(AREA_STATES)]

                    else:
                        # Set status
                        status = AreaStatus.READY

                    continue

                # get our virtual index based on priority
                v_idx = AREA_STATUS_PROCESS_PRIORITY[idx]

                if xg_vbank[v_idx]:
                    if AREA_STATES[v_idx] != AreaStatus.READY \
                            or not (st_armed or st_partial):

                        status = AREA_STATES[v_idx]

                        if status in (AreaStatus.ARMED_STAY,
                                      AreaStatus.DELAY_EXIT_1,
                                      AreaStatus.DELAY_EXIT_2):

                            if vbank[XGZWAreaBank.NIGHT]:
                                status += ' - Night'

                            elif vbank[XGZWAreaBank.INSTANT]:
                                status += ' - Instant'

                    if AREA_STATES[v_idx] == AreaStatus.DELAY_EXIT_1:
                        # Bump to DELAY_EXIT_2; we'll eventually hit
                        # the bottom of our while loop and move past that too
                        idx += 1

                elif AREA_STATES[v_idx] == AreaStatus.READY \
                        and not (st_armed or st_partial):
                    # Update
                    status = AreaStatus.NOT_READY \
                        if not vbank[XGZWAreaBank.UNKWN_01] \
                        else AreaStatus.NOT_READY_FORCEABLE

            if vbank[XGZWAreaBank.ALARM_FIRE] or \
                    vbank[XGZWAreaBank.ALARM_PANIC] or \
                    vbank[XGZWAreaBank.ALARM_BURGLAR] or \
                    vbank[XGZWAreaBank.ALARM_MEDICAL]:

                # Assign priority to 1
                priority = 1

            elif vbank[XGZWAreaBank.SENSOR_TROUBLE] or \
                    vbank[XGZWAreaBank.SENSOR_TAMPER] or \
                    vbank[XGZWAreaBank.SENSOR_BATTERY] or \
                    vbank[XGZWAreaBank.SENSOR_SUPERVISION] or \
                    self.__extra_area_status:

                # Assign priority to 2
                priority = 2

            elif st_partial or vbank[XGZWAreaBank.SENSOR_BYPASS]:
                # Assign priority to 3
                priority = 3

            elif st_armed:
                # Assign priority to 4
                priority = 4

            elif not vbank[XGZWAreaBank.READY]:
                # Assign priority to 5
                priority = 5

            # Update our sequence
            sequence = UltraSync.next_sequence(
                area.get('sequence', 0)) \
                if area.get('status') != status \
                else area.get('sequence', 0)

            area.update({
                'priority': priority,
                'states': {
                    'armed': st_armed,
                    'partial': st_partial,
                    'chime': st_chime,
                    'exit1': st_exit1,
                    'exit2': st_exit2,
                },
                'status': status,
                'sequence': sequence,
            })

        return True

    def zerowire_process_areas(self):
        """
        Process our area information based on current configuration

        """
        # The following was reverse-engineered from status.js on the Interlogix
        # ZeroWire (UltraSync) NX-595E Device:

        # from the function updateArea():
        for bank, area in self.areas.items():

            # define our mask
            mask = (1 << (bank % 8))

            # Prepare ourselves a virtual states for reference that can be
            # later indexed by name for readability. Basically in
            # status.js all references are by -> bank[idx:idx + 2];
            #
            # This just translate mappings to that:
            #   0:2 - index 0
            #   2:4 - index 1
            #   4:6 - index 2
            #   ...
            #   78:80 - index 39
            vbank = [int(area['bank_state'][s:s + 2], 16) & mask
                     for s in range(0, 80, 2)]

            # update our vbank to be more like the comnav one containing
            # only 17 entries:
            zw_vbank = [vbank[int(self.__xgzw_area_state_byte[s] / 2)]
                        for s in range(0, len(self.__xgzw_area_state_byte))]

            # Partially Armed State
            st_partial = bool(vbank[XGZWAreaBank.PARTIAL])

            # Armed State
            st_armed = bool(vbank[XGZWAreaBank.ARMED])

            # Exit Mode
            st_exit1 = bool(vbank[XGZWAreaBank.EXIT_MODE01])
            st_exit2 = bool(vbank[XGZWAreaBank.EXIT_MODE02])

            # Chime Set
            st_chime = bool(vbank[XGZWAreaBank.CHIME])

            # Priority, the lower, the higher it is; 6 being the lowest
            priority = 6

            # Now we'll attempt to detect our status
            status = None

            # Our initial index starting point
            idx = -1

            while not status:

                # Increment our working index
                idx += 1

                if idx >= len(AREA_STATES):
                    if self.__extra_area_status:
                        status = \
                            self.__extra_area_status[idx - len(AREA_STATES)]

                    else:
                        # Set status
                        status = AreaStatus.READY

                    continue

                # get our virtual index based on priority
                v_idx = AREA_STATUS_PROCESS_PRIORITY[idx]

                if zw_vbank[v_idx]:
                    if AREA_STATES[v_idx] != AreaStatus.READY \
                            or not (st_armed or st_partial):

                        status = AREA_STATES[v_idx]

                        if status in (AreaStatus.ARMED_STAY,
                                      AreaStatus.DELAY_EXIT_1,
                                      AreaStatus.DELAY_EXIT_2):

                            if vbank[XGZWAreaBank.NIGHT]:
                                status += ' - Night'

                            elif vbank[XGZWAreaBank.INSTANT]:
                                status += ' - Instant'

                    if AREA_STATES[v_idx] == AreaStatus.DELAY_EXIT_1:
                        # Bump to DELAY_EXIT_2; we'll eventually hit
                        # the bottom of our while loop and move past that too
                        idx += 1

                elif AREA_STATES[v_idx] == AreaStatus.READY \
                        and not (st_armed or st_partial):
                    # Update
                    status = AreaStatus.NOT_READY \
                        if not vbank[XGZWAreaBank.UNKWN_01] \
                        else AreaStatus.NOT_READY_FORCEABLE

            if vbank[XGZWAreaBank.ALARM_FIRE] or \
                    vbank[XGZWAreaBank.ALARM_PANIC] or \
                    vbank[XGZWAreaBank.ALARM_BURGLAR] or \
                    vbank[XGZWAreaBank.ALARM_MEDICAL]:

                # Assign priority to 1
                priority = 1

            elif vbank[XGZWAreaBank.SENSOR_TROUBLE] or \
                    vbank[XGZWAreaBank.SENSOR_TAMPER] or \
                    vbank[XGZWAreaBank.SENSOR_BATTERY] or \
                    vbank[XGZWAreaBank.SENSOR_SUPERVISION] \
                    or self.__extra_area_status:

                # Assign priority to 2
                priority = 2

            elif st_partial or vbank[XGZWAreaBank.SENSOR_BYPASS]:
                # Assign priority to 3
                priority = 3

            elif st_armed:
                # Assign priority to 4
                priority = 4

            elif not vbank[XGZWAreaBank.READY]:
                # Assign priority to 5
                priority = 5

            # Update our sequence
            sequence = UltraSync.next_sequence(
                area.get('sequence', 0)) \
                if area.get('status') != status \
                else area.get('sequence', 0)

            area.update({
                'priority': priority,
                'states': {
                    'armed': st_armed,
                    'partial': st_partial,
                    'chime': st_chime,
                    'exit1': st_exit1,
                    'exit2': st_exit2,
                },
                'status': status,
                'sequence': sequence,
            })

        return True

    def comnav_process_areas(self):
        """
        Process our area information based on current configuration

        """
        # A healthy panel sends one line of system fault text, such as
        # "No System Faults", while each real fault ends with a line break.
        # Like the panel's own status.js, only more than one line counts as
        # a fault, so this works whatever language the panel is set to.
        has_faults = len(self.__extra_area_status) > 1

        # The following was reverse-engineered from status.js on the ComNav
        # (UltraSync) NX-595E Device:

        # from the function updateArea():
        for bank, area in self.areas.items():

            # define our mask
            mask = (1 << (bank % 8))

            # Prepare ourselves a virtual states for reference that can be
            # later indexed by name for readability.
            vbank = [int(a) & mask for a in area['bank_state']]

            # Partially Armed State
            st_partial = bool(vbank[CNAreaBank.PARTIAL])

            # Armed State
            st_armed = bool(vbank[CNAreaBank.ARMED])

            # Exit Mode
            st_exit1 = bool(vbank[CNAreaBank.EXIT_MODE01])
            st_exit2 = bool(vbank[CNAreaBank.EXIT_MODE02])

            # Chime Set
            st_chime = bool(vbank[CNAreaBank.CHIME])

            # Priority, the lower, the higher it is; 6 being the lowest
            priority = 6

            # Now we'll attempt to detect our status
            status = None

            # Our initial index starting point
            idx = -1

            while not status:

                # increment our index by one
                idx += 1

                if idx >= len(AREA_STATES):
                    if self.__extra_area_status:
                        status = \
                            self.__extra_area_status[idx - len(AREA_STATES)]

                        # Convert 'No System Faults' to Not Ready
                        if status == 'No System Faults':
                            status = AreaStatus.NOT_READY_FORCEABLE

                    else:
                        # Set status
                        status = AreaStatus.READY

                    continue

                # get our virtual index based on priority
                v_idx = AREA_STATUS_PROCESS_PRIORITY[idx]

                if vbank[v_idx]:
                    if AREA_STATES[v_idx] != AreaStatus.READY \
                            or not (st_armed or st_partial):

                        status = AREA_STATES[v_idx]

                    if AREA_STATES[v_idx] == AreaStatus.DELAY_EXIT_1:
                        # Bump to DELAY_EXIT_2; we'll eventually hit
                        # the bottom of our while loop and move past that
                        # too
                        idx += 1

                elif AREA_STATES[v_idx] == AreaStatus.READY \
                        and not (st_armed or st_partial):
                    # Update
                    status = AreaStatus.NOT_READY

            if vbank[CNAreaBank.ALARM_FIRE] or \
                    vbank[CNAreaBank.ALARM_BURGLAR] or \
                    vbank[CNAreaBank.ALARM_PANIC] or \
                    vbank[CNAreaBank.ALARM_MEDICAL]:

                # Assign priority to 1
                priority = 1

            elif vbank[CNAreaBank.SENSOR_TROUBLE] or \
                    vbank[CNAreaBank.SENSOR_TAMPER] or \
                    vbank[CNAreaBank.SENSOR_BATTERY] or \
                    vbank[CNAreaBank.SENSOR_SUPERVISION] \
                    or has_faults:

                # Assign priority to 2
                priority = 2

            elif vbank[CNAreaBank.SENSOR_BYPASS] or st_partial:
                # Assign priority to 3
                priority = 3

            elif st_armed:
                # Assign priority to 4
                priority = 4

            elif vbank[CNAreaBank.READY]:
                # Assign priority to 5
                priority = 5

            # Update our sequence
            sequence = UltraSync.next_sequence(
                area.get('sequence', 0)) \
                if area.get('status') != status \
                else area.get('sequence', 0)

            area.update({
                'priority': priority,
                'states': {
                    'armed': st_armed,
                    'partial': st_partial,
                    'chime': st_chime,
                    'exit1': st_exit1,
                    'exit2': st_exit2,
                },
                'status': status,
                'sequence': sequence,
            })

        return True

    def process_zones(self):
        """
        Processes our zone/sensor information based on what was loaded in our
        configuration
        """
        return getattr(self, '{}_process_zones'.format(self.vendor))()

    def xgen_process_zones(self):
        """
        Updates our zone/sensor information based on new configuration
        """

        # The following was reverse-engineered from status.js
        # from the function updateZone():
        for bank, zone in self.zones.items():

            # some globals
            mask = 1 << bank % 8

            # Our initial offset
            idx = math.floor(bank / 8) * 2

            # Priority, the lower, the higher it is; 5 being the lowest
            priority = 5

            # prepare ourselves a virtual states for reference. Some xGen
            # firmware returns fewer state banks than ZeroWire panels; treat
            # missing banks as inactive instead of failing during login.
            vbank = [
                int(self._zbank[s][idx:idx + 2] or '0', 16) & mask
                if s < len(self._zbank) else 0
                for s in range(0, 18)]

            # Update our zone virtual bank
            self._zvbank[bank] = ''.join(
                [str(1 if b else 0) for b in vbank])

            # Track whether or not element is part of things
            can_bypass = not vbank[ZoneBank.BYPASS_DISABLED]

            if vbank[ZoneBank.UNKWN_05]:
                # red
                priority = 1

            elif vbank[ZoneBank.UNKWN_01] or vbank[ZoneBank.UNKWN_02] or \
                    vbank[ZoneBank.UNKWN_06] or vbank[ZoneBank.UNKWN_07] or \
                    vbank[ZoneBank.UNKWN_08] or vbank[ZoneBank.UNKWN_12]:
                # blue
                priority = 2

            elif vbank[ZoneBank.UNKWN_03] or vbank[ZoneBank.UNKWN_04]:
                # yellow
                priority = 3

            elif vbank[ZoneBank.UNKWN_00]:
                # grey
                priority = 4

            bank_no = 0

            status = None
            while not status:
                if vbank[bank_no]:
                    status = ZONE_STATES[bank_no]

                elif bank_no == 0:
                    status = ZoneStatus.READY

                # Increment our index
                bank_no += 1

            # Update our sequence
            sequence = UltraSync.next_sequence(
                zone.get('sequence', 0)) \
                if zone.get('bank_state') != self._zvbank[bank] \
                else zone.get('sequence', 0)

            zone.update({
                'priority': priority,
                'status': status,
                'can_bypass': can_bypass,
                'bank_state': self._zvbank[bank],
                'sequence': sequence,
            })
        return True

    def xgen8_process_zones(self):
        """
        Updates our zone/sensor information based on new configuration
        """

        # The following was reverse-engineered from status.js
        # from the function updateZone():
        for bank, zone in self.zones.items():

            # some globals
            mask = 1 << bank % 8

            # Our initial offset
            idx = math.floor(bank / 8) * 2

            # Priority, the lower, the higher it is; 5 being the lowest
            priority = 5

            # prepare ourselves a virtual states for reference
            vbank = [int(self._zbank[s][idx:idx + 2], 16) & mask
                     for s in range(0, 18)]

            # Update our zone virtual bank
            self._zvbank[bank] = ''.join(
                [str(1 if b else 0) for b in vbank])

            # Track whether or not element is part of things
            can_bypass = not vbank[ZoneBank.BYPASS_DISABLED]

            if vbank[ZoneBank.UNKWN_05]:
                # red
                priority = 1

            elif vbank[ZoneBank.UNKWN_01] or vbank[ZoneBank.UNKWN_02] or \
                    vbank[ZoneBank.UNKWN_06] or vbank[ZoneBank.UNKWN_07] or \
                    vbank[ZoneBank.UNKWN_08] or vbank[ZoneBank.UNKWN_12]:
                # blue
                priority = 2

            elif vbank[ZoneBank.UNKWN_03] or vbank[ZoneBank.UNKWN_04]:
                # yellow
                priority = 3

            elif vbank[ZoneBank.UNKWN_00]:
                # grey
                priority = 4

            bank_no = 0

            status = None
            while not status:
                if vbank[bank_no]:
                    status = ZONE_STATES[bank_no]

                elif bank_no == 0:
                    status = ZoneStatus.READY

                # Increment our index
                bank_no += 1

            # Update our sequence
            sequence = UltraSync.next_sequence(
                zone.get('sequence', 0)) \
                if zone.get('bank_state') != self._zvbank[bank] \
                else zone.get('sequence', 0)

            zone.update({
                'priority': priority,
                'status': status,
                'can_bypass': can_bypass,
                'bank_state': self._zvbank[bank],
                'sequence': sequence,
            })
        return True

    def zerowire_process_zones(self):
        """
        Updates our zone/sensor information based on new configuration

        """

        # The following was reverse-engineered from status.js
        # from the function updateZone():
        for bank, zone in self.zones.items():

            # some globals
            mask = 1 << bank % 8

            # Our initial offset
            idx = math.floor(bank / 8) * 2

            # Priority, the lower, the higher it is; 5 being the lowest
            priority = 5

            # prepare ourselves a virtual states for reference
            vbank = [int(self._zbank[s][idx:idx + 2], 16) & mask
                     for s in range(0, 18)]

            # Update our zone virtual bank
            self._zvbank[bank] = ''.join(
                [str(1 if b else 0) for b in vbank])

            # Track whether or not element is part of things
            can_bypass = not vbank[ZoneBank.BYPASS_DISABLED]

            if vbank[ZoneBank.UNKWN_05]:
                # red
                priority = 1

            elif vbank[ZoneBank.UNKWN_01] or vbank[ZoneBank.UNKWN_02] or \
                    vbank[ZoneBank.UNKWN_06] or vbank[ZoneBank.UNKWN_07] or \
                    vbank[ZoneBank.UNKWN_08] or vbank[ZoneBank.UNKWN_12]:
                # blue
                priority = 2

            elif vbank[ZoneBank.UNKWN_03] or vbank[ZoneBank.UNKWN_04]:
                # yellow
                priority = 3

            elif vbank[ZoneBank.UNKWN_00]:
                # grey
                priority = 4

            bank_no = 0

            status = None
            while not status:
                if vbank[bank_no]:
                    status = ZONE_STATES[bank_no]

                elif bank_no == 0:
                    status = ZoneStatus.READY

                # Increment our index
                bank_no += 1

            # Update our sequence
            sequence = UltraSync.next_sequence(
                zone.get('sequence', 0)) \
                if zone.get('bank_state') != self._zvbank[bank] \
                else zone.get('sequence', 0)

            zone.update({
                'priority': priority,
                'status': status,
                'can_bypass': can_bypass,
                'bank_state': self._zvbank[bank],
                'sequence': sequence,
            })
        return True

    def comnav_process_zones(self):
        """
        Updates our zone/sensor information based on new configuration

        """

        # The following was reverse-engineered from status.js
        # from the function updateZone():
        for bank, zone in self.zones.items():

            # some globals
            mask = 1 << bank % 16

            # Our initial offset
            idx = math.floor(bank / 16)

            # Priority, the lower, the higher it is; 5 being the lowest
            priority = 5

            # prepare ourselves a virtual states for reference
            vbank = [bool(int(self._zbank[s][idx]) & mask)
                     for s in range(0, len(self._zbank))]

            # Update our zone virtual bank
            self._zvbank[bank] = ''.join(
                [str(1 if b else 0) for b in vbank])

            # Track whether or not element is part of things
            can_bypass = not vbank[ZoneBank.UNKWN_03]

            if vbank[ZoneBank.UNKWN_05]:
                # red
                priority = 1

            elif vbank[ZoneBank.UNKWN_01] or vbank[ZoneBank.UNKWN_02] or \
                    vbank[ZoneBank.UNKWN_06] or vbank[ZoneBank.UNKWN_07]:

                # blue
                priority = 2

            elif vbank[ZoneBank.UNKWN_03] or vbank[ZoneBank.UNKWN_04]:
                # yellow
                priority = 3

            elif vbank[ZoneBank.UNKWN_00]:
                # grey
                priority = 4

            bank_no = 0

            status = None
            while not status:
                if vbank[bank_no]:
                    status = ZONE_STATES[bank_no]

                elif bank_no == 0:
                    status = ZoneStatus.READY

                # Increment our index
                bank_no += 1

            # Update our sequence
            sequence = UltraSync.next_sequence(
                zone.get('sequence', 0)) \
                if zone.get('bank_state') != self._zvbank[bank] \
                else zone.get('sequence', 0)

            zone.update({
                'priority': priority,
                'status': status,
                'can_bypass': can_bypass,
                'bank_state': self._zvbank[bank],
                'sequence': sequence,
            })

        return True

    def _zones(self):
        """
        Parses the Zone from our Ultrasync Panel
        """

        if not self.session_id and not self.login():
            return False

        logger.info('Retrieving initial Zone/Sensor information.')

        # Perform our Query
        response = self.__get('/user/zones.htm', rtype=HubResponseType.RAW)
        if not response:
            return False

        #
        # Get our Zone Sequence
        #

        # Interlogix and XGen look like this:
        #  var zoneSequence = [110,0,2,73,8,38,0,0,0,10,83,0,0,0,0,0,16,0];
        #
        # ComNav and XGen8 looks like this:
        #  var zoneSequence = new Array(27,0,0,0,239,182,0,0)
        match = re.search(
            r'var zoneSequence\s*=\s*'
            r'((new\s+)?Array)?[\[(](?P<sequence>[^\])]+)[\])];.*',
            response, re.M)
        if not match:
            # No match and/or bad login
            return False
        self._zsequence = json.loads(
            '[{}]'.format(match.group('sequence')))

        #
        # Get our Zone Sequence
        #
        if self.vendor in (NX595EVendor.ZEROWIRE, NX595EVendor.XGEN,
                           NX595EVendor.XGEN8):
            # XGen and Interlogix look like this:
            #  var zoneStatus = ["0100000000...000000"];

            # XGen8 looks like this
            #  var zoneStatus =["000000000000","000000000000", ... ];

            match = re.search(
                r'var zoneStatus\s*=\s*'
                r'((new\s+)?Array)?[\[(](?P<states>[^\])]+)[\])];.*',
                response, re.M)
            if not match:
                # No match and/or bad login
                return False
            self._zbank = json.loads('[{}]'.format(match.group('states')))

        else:  # self.vendor is NX595EVendor.COMNAV

            #  var zoneStatus = new Array(new Array(0,0),new Array(0,0),...
            match = re.search(
                r'var zoneStatus\s*=\s*'
                r'(new\s+)?Array\((?P<states>[^;]+?)\);.*', response, re.M)
            if not match:
                # No match and/or bad login
                return False

            # At this point we still have to further parse our many, many
            # 'new Array(x,y,z..)' entries...; We want to update our match
            match = re.findall(
                r'(?:new\s+)?Array\((?P<states>[^)]+)\)\s*'
                r'(?=$|,\s*(?:new\s+)?Array\()', match.group('states'))

            self._zbank = json.loads(
                '[{}]'.format(','.join(['[{}]'.format(x) for x in match])))

        #
        # Get our Zone Names
        #

        # Interlogix an XGen looks like:
        #  var zoneNames = ["Front%20door","Garage%20Door","..."];
        #
        # ComNav and XGen8 looks like this:
        #  var zoneNames = new Array("Front%20door","Garage%20Door","...");
        match = re.search(
            r'var zoneNames\s*=\s*'
            r'((new\s+)?Array)?[\[(](?P<zone_names>[^\])]+)[\])];.*',
            response, re.M)
        if not match:
            # No match and/or bad login
            return False

        zone_names = json.loads('[{}]'.format(match.group('zone_names')))

        # ComNav v0.106 does not support naming of zones. Determine if
        # we're this version
        zone_naming = False if self.vendor == NX595EVendor.COMNAV \
            and float(self.version) <= 0.106 else True

        # Store our Zones:
        # The following are unused sensors:
        # - '%21' == '!'
        # - '%2D' == '-'
        # Without zone naming, zones in use have blank names, so only a
        # '!' name marks an unused zone (the panel's own page hides these
        # too).
        unused = ('%21', '!', '%2D', '-', '') if zone_naming \
            else ('%21', '!')
        self.zones = \
            {x: {'name': unquote(y).strip()
                 if unquote(y).strip()
                 else 'Sensor {}'.format(x + 1), 'bank': x}
             for x, y in enumerate(zone_names)
             if y not in unused}

        #
        # Get our Master Status
        #
        if self.vendor == NX595EVendor.ZEROWIRE:
            # It looks like this in the zone.htm response:
            #  var master = 1; # 1 if master, 0 if not
            match = re.search(
                r'var ismaster\s*=\s*(?P<flag>[01]+).*', response, re.M)
            if not match:
                # No match and/or bad login
                return False
            self.__is_master = True if int(match.group('flag')) else False

            #
            # Get our Installer Status
            #
            # It looks like this in the zone.htm response:
            #  var installer = 1; # 1 if installer, 0 if not
            match = re.search(
                r'var isinstaller\s*=\s*(?P<flag>[01]+).*', response, re.M)
            if not match:
                # No match and/or bad login
                return False
            self.__is_installer = True if int(match.group('flag')) else False

        return self.process_zones()

    def _area_status_update(self, bank=0):
        """
        Performs an area status check
        """
        return getattr(self, '_{}_area_status_update'
                             .format(self.vendor))(bank=bank)

    def _store_area_bank_state(self, bank, bank_state):
        """
        Stores a new area bank state on every area that the bank covers
        """
        # Each area bank holds the state of a group of 8 areas (bank 0 is
        # areas 1 to 8), one bit per area.  The panel's own status.js
        # works the same way, so every area in the group gets the update.
        for area_no, area in self.areas.items():
            if math.floor(area_no / 8) == bank:
                area['bank_state'] = bank_state

    def _zerowire_area_status_update(self, bank=0):
        """
        Performs a area status check for the Interlogix ZeroWire Hub

        A status response could look like this:
        {
            "time":"5F834156",
            "abank":0,
            "aseq":109,
            "bankstates":"0100000000000000000000000000000000000100\
                          0000000000000000000000000000000000000000",
            "entry":[0,0,0,0],
            "exit":[0,0,0,0],
            "system":[],
            "zwtmp":[]
        }

        """

        logger.debug(
            'Updating Area information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Area Bank
            'arsel': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/status.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Store our Fault Status (if set)
        self.__extra_area_status = \
            [unquote(e).strip() for e in response.get('system', [])]

        # Update our bank states
        self._store_area_bank_state(bank, response['bankstates'])

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _xgen_area_status_update(self, bank=0):
        """
        Performs a area status check for the Interlogix xGen Hub

        A status response could look like this:
        {
            "time":"5F834156",
            "abank":0,
            "aseq":109,
            "bankstates":"0300000000000000000000000000000000000100\
                          0000000000000000000000000000000000000000",
            "entry":[0,0],
            "exit":[0,0],
            "system":[],
            "zwtmp":[]
        }

        """

        logger.debug(
            'Updating Area information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Area Bank
            'arsel': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/status.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Store our Fault Status (if set)
        self.__extra_area_status = \
            [unquote(e).strip() for e in response.get('system', [])]

        # Update our bank states
        self._store_area_bank_state(bank, response['bankstates'])

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _xgen8_area_status_update(self, bank=0):
        """
        Performs a area status check for the Interlogix xGen8 Hub

        A status response could look like this:
        {
            "time":"5F834156",
            "abank":0,
            "aseq":109,
            "bankstates":"0300000000000000000000000000000000000100\
                          0000000000000000000000000000000000000000",
            "entry":[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0,0,0,0],
            "exit":[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                    0,0,0,0,0,0,0,0,0,0,0,0],
            "system":[],
            "zwtmp":[]
        }
        """

        logger.debug(
            'Updating Area information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Area Bank
            'arsel': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/status.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Store our Fault Status (if set)
        self.__extra_area_status = \
            [unquote(e).strip() for e in response.get('system', [])]

        # Update our bank states
        self._store_area_bank_state(bank, response['bankstates'])

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _comnav_area_status_update(self, bank=0):
        """
        Performs a area status check for the ComNav Hub

        A status response could look like this:
            <response>
              <abank>0</abank>
              <aseq>125</aseq>
              <stat0>0</stat0>
              <stat1>0</stat1>
              <stat2>0</stat2>
              <stat3>0</stat3>
              <stat4>0</stat4>
              <stat5>0</stat5>
              <stat6>0</stat6>
              <stat7>0</stat7>
              <stat8>0</stat8>
              <stat9>0</stat9>
              <stat10>0</stat10>
              <stat11>0</stat11>
              <stat12>0</stat12>
              <stat13>0</stat13>
              <stat14>0</stat14>
              <stat15>0</stat15>
              <stat16>0</stat16>
              <sysflt>No System Faults</sysflt>
            </response>

        """

        logger.debug(
            'Updating Area information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Area Bank
            'arsel': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/status.xml', rtype=HubResponseType.XML, payload=payload)
        if not response:
            return None

        try:
            # Store our Fault Status (if set)
            self.__extra_area_status = \
                re.split(r'\r*\n', response.find('sysflt').text)

        except (AttributeError, TypeError):
            # Not set (or not found); either way we don't need to
            # worry... set our flag to None and move along...
            # An empty <sysflt> lands here too and means no faults.
            self.__extra_area_status = []

        try:
            bank_state = [int(response.find('stat{}'.format(x)).text)
                          for x in range(0, 17)]

        except (AttributeError, TypeError, ValueError):
            # A <statX> stanza was missing, empty or not a number; keep the
            # areas as they were rather than storing a broken state
            return None

        self._store_area_bank_state(bank, bank_state)
        return response

    def _zone_status_update(self, bank=0):
        """
        Performs a zone status check
        """
        return getattr(self, '_{}_zone_status_update'
                             .format(self.vendor))(bank=bank)

    def _zerowire_zone_status_update(self, bank=0):
        """
        Performs a zone status check for the Interlogix Zerowire Hub

        A status response could look like this:
        {
            "time":"5F8DE0C6",
            "zbank":0,
            "zseq":134,
            "bankstates":"000000000000000000000000",
            "system":[]
        }
        """

        logger.debug(
            'Updating Zone/Sensor information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Zone Bank
            'state': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/zstate.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Update our bank states
        self._zbank[bank] = response['bankstates']

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _xgen_zone_status_update(self, bank=0):
        """
        Performs a zone status check for the Interlogix xGen Hub

        A status response could look like this:
        {
            "time":"5F8DE0C6",
            "zbank":0,
            "zseq":134,
            "bankstates":"000000000000000000000000",
            "system":[]
        }
        """

        logger.debug(
            'Updating Zone/Sensor information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Zone Bank
            'state': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/zstate.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Update our bank states
        self._zbank[bank] = response['bankstates']

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _xgen8_zone_status_update(self, bank=0):
        """
        Performs a zone status check for the Interlogix xGen8 Hub

        A status response could look like this:
        {
            "time":"5F8DE0C6",
            "zbank":0,
            "zseq":134,
            "bankstates":"DE05",
            "system":[]
        }
        """

        logger.debug(
            'Updating Zone/Sensor information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Zone Bank
            'state': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/zstate.json', rtype=HubResponseType.JSON, payload=payload)
        if not response:
            return None

        # Update our bank states (by coverting it back to binary)
        self._zbank[bank] = response['bankstates']

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        return response

    def _comnav_zone_status_update(self, bank=0):
        """
        Performs a zone status check for the ComNav Hub

        A status response could look like this:
            <response>
              <zstate>0</zstate>
              <zseq>153</zseq>
              <zdat>21,0,0,10,0,0,0,0,0,0,0,1,0,0</zdat>
            </response>
        """

        logger.debug(
            'Updating Zone/Sensor information on bank {}'.format(bank))

        if not self.session_id and not self.login():
            return None

        payload = {
            'sess': self.session_id,

            # Select the Zone Bank
            'state': bank,
        }

        # Perform our Query
        response = self.__get(
            '/user/zstate.xml', rtype=HubResponseType.XML, payload=payload)
        if not response:
            return None

        # Update our bank states
        try:
            for no, val in enumerate(response.find('zdat').text.split(',')):
                self._zbank[bank][no] = int(val)

        except AttributeError:
            # <zdat> stanza was not found
            return None

        return response

    def history(self):

        """
        Parses the History Information from the UltraSync panel

        At this time, this feature is only supported by the COMNAV panels
        """

        if self.vendor != NX595EVendor.COMNAV:
            # Only vendor that supports this right now is COMNAV
            # Silently returned a positive status
            return True

        if not self.session_id and not self.login():
            return False

        logger.debug('Retrieving initial History information.')

        # Perform our Query
        response = self.__get('/user/history.htm', rtype=HubResponseType.RAW)
        if not response:
            return False

        #
        # Extract the History
        #

        match = re.search(
            r'<textarea[^>]*id=["\']event["\'][^>]*>(.*?)<\/textarea>',
            response,
            re.DOTALL | re.IGNORECASE
            )

        if not match:
            logger.warning("Failed to gather history data from response")
            self.history_data = {}
            return True
        lines = match.group(1).strip().splitlines()

        # System events (like an automatic test) have no user line, so they
        # are only 4 lines long.  They are skipped quietly, in any language.
        time_labels = ('Time:', ) + tuple(
            language['time'] for language in HISTORY_LANGUAGES.values())
        date_labels = ('Date:', ) + tuple(
            language['date'] for language in HISTORY_LANGUAGES.values())
        if len(lines) == 4 and \
                lines[2].strip().startswith(time_labels) and \
                lines[3].strip().startswith(date_labels):
            logger.debug('Skipping history event without a user')
            self.history_data = {}
            return True

        if len(lines) < 5:
            logger.warning("Unexpected history format, not enough lines")
            self.history_data = {}
            return True

        # Clean lines and extract parts
        lines = [line.strip().strip('*') for line in lines]
        action = lines[0]
        area_name = lines[1]
        user = lines[2]
        time_str = lines[3].split("Time:")[1].strip() if "Time:" in lines[3] else ""
        date_str = lines[4].split("Date:")[1].strip() if "Date:" in lines[4] else ""

        # A panel set to another language uses its own labels, such as
        # "Tijd:" and "Datum:" in Dutch.  Both labels must come from the same
        # language, so the right month names are used.
        for language in HISTORY_LANGUAGES.values():
            if time_str or date_str:
                # The English labels were found.
                break

            if language['time'] not in lines[3] or \
                    language['date'] not in lines[4]:
                # The panel is not set to this language.
                continue

            time_str = lines[3].split(language['time'])[1].strip()
            date_str = lines[4].split(language['date'])[1].strip()

            # The date is a day and a month, such as "4 Okt".  Swap the
            # month for its English name so it can be read.
            parts = date_str.split()
            if len(parts) == 2:
                date_str = '{} {}'.format(
                    parts[0],
                    language['months'].get(parts[1].lower(), parts[1]))

        # Parse datetime to ISO format
        timestamp = None
        try:
                now = datetime.now()
                parsed_dt = datetime.strptime(f"{date_str} {now.year} {time_str}", "%d %b %Y %H:%M")

                # Adjust if date is in future (i.e., from last year)
                if (parsed_dt - now).days > 30:
                    parsed_dt = parsed_dt.replace(year=now.year - 1)

                timestamp = parsed_dt.isoformat()
        except Exception as e:
                logger.warning(f"Could not parse timestamp: {e}")

         # Store our history data:
        self.history_data = {
               1: {
                   'action': action,
                   'area_name': area_name,
                   'user': user,
                   'timestamp': timestamp,
                }
            }

        return True

    def output_control(self):
        """
        Parses the Output Control from the UltraSync panel

        At this time, this feature is only supported by the COMNAV panels
        """

        if self.vendor != NX595EVendor.COMNAV:
            # Only vendor that supports this right now is COMNAV
            # Silently returned a positive status
            return True

        if not self.session_id and not self.login():
            return False

        logger.debug('Retrieving initial Output Control information.')

        # Perform our Query
        response = self.__get('/user/outputs.htm', rtype=HubResponseType.RAW)
        if not response:
            return False

        # Regex to capture output names and states
        name_pattern = re.compile(
            r'var oname(\d) = decodeURIComponent'
            r'\(decode_utf8\("([^"]*)"\)\);')
        state_pattern = re.compile(r'var ostate(\d) = "(\d)";')

        # Extract names and states
        names = {int(m.group(1)): unquote(m.group(2))
                for m in name_pattern.finditer(response)}
        states = {int(m.group(1)): m.group(2)
                for m in state_pattern.finditer(response)}

            # Store our outputs:
        for i in range(1, max(len(names), len(states)) + 1):
            self.outputs[i] = {
                'name': names.get(i, ''),
                'state': states.get(i, '0'),
            }

        return True

    def set_output_control(self, output, state):
        """
        Sets output control on/off

        At this time, this feature is only supported by the COMNAV panels
        """
        if not self.session_id and not self.login():
            return False

        if self.vendor != NX595EVendor.COMNAV:
            # Only vendor that supports this right now is COMNAV
            logger.error(
                'Output control not implemented for vendor {}'.format(
                    self.vendor))
            return False

        if not isinstance(output, int) or output not in self.outputs.keys():
            logger.error(
                '{} is not valid output'.format(output))
            return False

        # A boolean for tracking any errors
        has_error = False

        # Start our payload off with our session identifier
        payload = {
            'sess': self.session_id,
        }

        # Update payload with variables
        payload.update({
            'onum': output,
            'ostate': state
        })

        # Send our response
        response = self.__get('/user/output.cgi', payload=payload)
        if not response:
            logger.info(
                'Failed to set state={} for output {}'.format(state, output))
            has_error = True

        logger.info(
            'Set state={} for output {} successfully'.format(state, output))

        return not has_error

    def _sequence(self):
        """
        Returns the sequences for both the zones, entries, and areas
        """
        return getattr(self, '_{}_sequence'.format(self.vendor))()

    def _zerowire_sequence(self):
        """
        Returns the sequences for both the zones, entries, and areas

        A sequence response could look like this:
        {
            "time":"5F83415C",
            "area":[50,0,0,0,0,0,0,0,0,0,0,0],
            "zone":[82,1,3,242,0,0,0,0,0,0,0,0,0,0,0,0,0,0],
            "chime":[3,0,0,0],
            "config":12345,
            "zwdevice":67890
        }

        A sequence is a way of polling the panel to see if there is anything
        new to report. If there are no changes, then the sequence values
        remain unchanged.

        If a sequence value is changed, the index of the 'area' is the bank
        that was updated.  Each area bank covers a group of 8 areas, so if
        index 0 was updated, then something in Areas 1 to 8 changed.
        It is up to the user to call for an _area_status_update() with the
        respected index that needs updating.

        The same goes for if a 'zone' bank changes; a call to
        _zone_status_update() is required to be called referencing the
        respected bank that changed.

        """
        if not self.session_id and not self.login():
            return None

        # Perform our Query
        response = self.__get('/user/seq.json', rtype=HubResponseType.JSON)
        if not response:
            return None

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        perform_area_update = False
        perform_zone_update = False

        # Process Zones/Sensors first
        for bank, sequence in enumerate(self._zsequence):
            if sequence != response['zone'][bank]:
                logger.debug('Zone Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._zsequence[bank] = response['zone'][bank]
                self._zone_status_update(bank=bank)
                perform_zone_update = True

        # Process Area now
        for bank, sequence in enumerate(self._asequence):
            if sequence != response['area'][bank]:
                logger.debug('Area Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._asequence[bank] = response['area'][bank]
                self._area_status_update(bank=bank)
                perform_area_update = True

        if perform_zone_update:
            # Update our zone sequence
            self._zsequence = response['zone']

            # Process all of our triggered zones/sensors
            self.process_zones()

        if perform_area_update:
            # Process all of our triggered areas
            self.process_areas()

        return response

    def _xgen_sequence(self):
        """
        Returns the sequences for both the zones, entries, and areas

        A sequence response could look like this:
        {
            "time":"5F83415C",
            "area":[50],
            "zone":[82,1,3,242,0,0,0,0,0,0,0,0,0,0,0,0,0,0],
            "chime":[3,0,0,0],
            "config":12345,
            "zwdevice":67890
        }

        A sequence is a way of polling the panel to see if there is anything
        new to report. If there are no changes, then the sequence values
        remain unchanged.

        If a sequence value is changed, the index of the 'area' is the bank
        that was updated.  Each area bank covers a group of 8 areas, so if
        index 0 was updated, then something in Areas 1 to 8 changed.
        It is up to the user to call for an _area_status_update() with the
        respected index that needs updating.

        The same goes for if a 'zone' bank changes; a call to
        _zone_status_update() is required to be called referencing the
        respected bank that changed.

        """
        if not self.session_id and not self.login():
            return None

        # Perform our Query
        response = self.__get('/user/seq.json', rtype=HubResponseType.JSON)
        if not response:
            return None

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        perform_area_update = False
        perform_zone_update = False

        # Process Zones/Sensors first
        for bank, sequence in enumerate(self._zsequence):
            if sequence != response['zone'][bank]:
                logger.debug('Zone Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._zsequence[bank] = response['zone'][bank]
                self._zone_status_update(bank=bank)
                perform_zone_update = True

        # Process Area now
        for bank, sequence in enumerate(self._asequence):
            if bank >= len(response['area']):
                # We're done
                break

            if sequence != response['area'][bank]:
                logger.debug('Area Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._asequence[bank] = response['area'][bank]
                self._area_status_update(bank=bank)
                perform_area_update = True

        if perform_zone_update:
            # Update our zone sequence
            self._zsequence = response['zone']

            # Process all of our triggered zones/sensors
            self.process_zones()

        if perform_area_update:
            # Process all of our triggered areas
            self.process_areas()

        return response

    def _xgen8_sequence(self):
        """
        Returns the sequences for both the zones, entries, and areas

        A sequence response could look like this:
        {
            "time":"60D1B269",
            "area":[50],
            "zone":[160,0,0,83,196,79,0,0,140,0,43,62,234,0,0],
            "chime":[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
                     0,0,0,0,0,0,0,0,0,0,0,0],
            "config":30757,
            "zwdevice":15396
        }

        A sequence is a way of polling the panel to see if there is anything
        new to report. If there are no changes, then the sequence values
        remain unchanged.

        If a sequence value is changed, the index of the 'area' is the bank
        that was updated.  Each area bank covers a group of 8 areas, so if
        index 0 was updated, then something in Areas 1 to 8 changed.
        It is up to the user to call for an _area_status_update() with the
        respected index that needs updating.

        The same goes for if a 'zone' bank changes; a call to
        _zone_status_update() is required to be called referencing the
        respected bank that changed.

        """
        if not self.session_id and not self.login():
            return None

        # Perform our Query
        response = self.__get('/user/seq.json', rtype=HubResponseType.JSON)
        if not response:
            return None

        # Convert Hex time to Local Date Time
        response['time'] = datetime.fromtimestamp(
            int(response['time'], 16)).strftime('%Y-%m-%d %H:%M:%S')

        perform_area_update = False
        perform_zone_update = False

        # Process Zones/Sensors first
        for bank, sequence in enumerate(self._zsequence):
            if sequence != response['zone'][bank]:
                logger.debug('Zone Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._zsequence[bank] = response['zone'][bank]
                self._zone_status_update(bank=bank)
                perform_zone_update = True

        # Process Area now
        for bank, sequence in enumerate(self._asequence):
            if bank >= len(response['area']):
                # We're done
                break

            if sequence != response['area'][bank]:
                logger.debug('Area Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._asequence[bank] = response['area'][bank]
                self._area_status_update(bank=bank)
                perform_area_update = True

        if perform_zone_update:
            # Update our zone sequence
            self._zsequence = response['zone']

            # Process all of our triggered zones/sensors
            self.process_zones()

        if perform_area_update:
            # Process all of our triggered areas
            self.process_areas()

        return response

    def _comnav_sequence(self):
        """
        Returns the sequences for both the zones, entries, and areas

        A sequence response could look like this:
            <response>
              <areas>124</areas>
              <zones>21,0,0,10,0,0,0,0,0,0,0,1,0,0</zones>
            </response>

        Some older models, will only have a response like so:
            <response>
              <areas>124</areas>
              <zones>21,0</zones>
            </response>


        A sequence is a way of polling the panel to see if there is anything
        new to report. If there are no changes, then the sequence values
        remain unchanged.

        If a sequence value is changed, the index of the 'area' is the bank
        that was updated.  Each area bank covers a group of 8 areas, so if
        index 0 was updated, then something in Areas 1 to 8 changed.
        It is up to the user to call for an _area_status_update() with the
        respected index that needs updating.

        The same goes for if a 'zone' bank changes; a call to
        _zone_status_update() is required to be called referencing the
        respected bank that changed.

        """
        if not self.session_id and not self.login():
            return None

        # Perform our Query
        response = self.__get('/user/seq.xml', rtype=HubResponseType.XML)
        if not response:
            return None


        perform_area_update = False
        perform_zone_update = False

        # Process Zones/Sensors first
        # Update our zone sequences
        try:
            z_seq = [int(x) for x in response.find('zones').text.split(',')]
            a_seq = [int(x) for x in response.find('areas').text.split(',')]

        except AttributeError:
            # <zones> and/or <areas> stanza was not found
            return None

        # Process Zones/Sensors first
        for bank, sequence in enumerate(z_seq):
            if sequence != self._zsequence[bank]:
                logger.debug('Zone Bank {}:{} changed'.format(bank, sequence))
                # We need to update our sequence here
                self._zsequence[bank] = z_seq[bank]
                self._zone_status_update(bank=bank)
                perform_zone_update = True

        # Process Area now
        for bank, sequence in enumerate(a_seq):
            if sequence != self._asequence[bank]:
                logger.debug('Area Bank {}:{} changed'.format(bank, sequence))
                # We need to update our status here
                self._asequence[bank] = a_seq[bank]
                self._area_status_update(bank=bank)
                perform_area_update = True

        if perform_zone_update:
            # Process all of our triggered zones/sensors
            self.process_zones()

        if perform_area_update:
            # Process all of our triggered areas
            self.process_areas()

        return response

    @staticmethod
    def _uc331_session_id(response):
        """Returns the session id in an NX-596 login reply, or None."""
        # The logged in page calls setNamePin(name, ..., session, ...).  The
        # session is its only quoted value made of 32 hex characters.
        for match in re.finditer(r'setNamePin\((?P<args>[^)]*)\)', response):
            ids = re.findall(
                r'[\'"]([0-9a-fA-F]{32})[\'"]', match.group('args'))
            if len(ids) == 1:
                return ids[0]

        # Not an NX-596 login reply
        return None

    def _uc331_login(self, response, session):
        """Finishes logging in to an NX-596 (UC331) panel."""
        # From here on every request goes to the NX-596 web page
        self.session_id = session
        self.vendor = NX595EVendor.UC331
        self.__uc331_login_page = response

        # The web page version is part of its script paths, like
        #   uc331/v_uc331_0.226/scripts/controllers/lang.js
        match = re.search(r'v_uc331_0?(?P<version>[0-9]\.[0-9.]*)', response)
        if match:
            self.version = match.group('version')

        logger.debug('Detected {} panel, Web Interface v{}'.format(
            self.vendor, self.version))

        # Read every area and zone.  A lost session is not retried here,
        # since this already is a login.
        if not self._uc331_sequence(auth_on_fail=False):
            logger.error('Failed to authenticate to {}'.format(self.host))
            return False

        # Update our time reference
        self.__updated = datetime.now()
        return True

    def _uc331_post(self, command, data=None):
        """Posts one request to an NX-596 panel and returns the raw reply."""
        # Every request carries the session, the request number and its
        # data.  The panel's own page always starts the data with an empty
        # "" entry.  It packs text the older MessagePack way, which
        # use_bin_type=False matches byte for byte.
        payload = {'': ''}
        payload.update(data or {})
        content = msgpack.packb(
            {'se': self.session_id, 'cmd': command, 'da': payload},
            use_bin_type=False)

        # Prepare our headers the same way as for the other panels
        headers = {
            'Referer': 'http://{}/login.htm'.format(self.host),
            'User-Agent': self.user_agent
        }

        url = '{}/data.json'.format(self.url)
        logger.trace('MSGPACK POST Request to {} (cmd={})'.format(
            url, command))

        try:
            request = self.session.post(
                url, data=content, auth=self.auth, headers=headers,
                verify=self.verify, timeout=self.timeout,
                allow_redirects=False)

        except requests.exceptions.RequestException as e:
            # The panel could not be reached; the caller decides what to log
            logger.debug('Request exception: {}'.format(e))
            return None

        logger.trace('URL: {}, status_code: {}'.format(
            url, request.status_code))
        return request

    @staticmethod
    def _uc331_unpack(content):
        """Reads an NX-596 reply.  Raises ValueError if it can't be read."""
        try:
            return msgpack.unpackb(
                content, raw=False, strict_map_key=False,
                unicode_errors='replace')

        except msgpack.ExtraData as e:
            # Some replies carry extra bytes after a complete answer
            return e.unpacked

        except (TypeError, msgpack.UnpackException) as e:
            # Not something MessagePack can read
            raise ValueError(str(e))

    def _uc331_request(self, command, data=None, auth_on_fail=False):
        """
        Sends one request to an NX-596 (UC331) panel and returns its reply.

        Only reads may pass auth_on_fail, so a command is never sent twice.
        """
        request = self._uc331_post(command, data=data)

        # A failed connection, a 404, a redirect or the login page means
        # the session may be gone.  The panel's own page logs in again on
        # a 404.  A session the panel forgot is answered with a redirect
        # (a 301) to its login page.
        if request is None or \
                request.status_code == requests.codes.not_found or \
                300 <= request.status_code < 400 or \
                request.content.lstrip()[:1] == b'<':

            if request is not None:
                # The panel no longer knows this session
                self.session_id = None

            if auth_on_fail and self.login():
                # Read once more with the new session
                return self._uc331_request(command, data=data)

            logger.error('Failed to query {}/data.json'.format(self.url))
            return None

        if request.status_code != requests.codes.ok:
            logger.error('Failed to query {}/data.json'.format(self.url))
            return None

        try:
            reply = UltraSync._uc331_unpack(request.content)

        except ValueError as e:
            # The panel answered with something that isn't MessagePack
            logger.error('Failed to read the reply from {}'.format(self.host))
            logger.debug('MessagePack exception: {}'.format(e))
            return None

        # Some replies carry an "error" entry.  Code 1 means it worked
        # (the panel says "Program Success"); anything else failed.
        if isinstance(reply, dict) and 'error' in reply:
            error = reply['error']
            if not isinstance(error, dict) or error.get('code') != 1:
                logger.error('{} refused the request: {}'.format(
                    self.host, error.get('message')
                    if isinstance(error, dict) else error))
                return None

        return reply

    def _uc331_sequence(self, auth_on_fail=True):
        """
        Reads every area and zone from an NX-596 (UC331) panel
        """
        # These panels have no change counters like the classic pages, so
        # both lists are read every time, as the panel's own page does
        reply = self._uc331_request(
            UC331Command.AREAS_GET, auth_on_fail=auth_on_fail)
        if reply is None or not self._uc331_store_areas(reply):
            return False

        reply = self._uc331_request(
            UC331Command.ZONES_GET, auth_on_fail=auth_on_fail)
        return reply is not None and self._uc331_store_zones(reply)

    def _uc331_store_areas(self, reply):
        """Stores the areas from an NX-596 AREAS_GET reply."""
        # The panel's own page reads them from an "areas" list, each one
        # with an id (0 is Area 1), a name (na) and its status bits (st)
        items = reply.get('areas') if isinstance(reply, dict) else None
        if not isinstance(items, list):
            logger.error('Unexpected area reply from {}'.format(self.host))
            return False

        for item in items:
            # Skip anything that isn't a complete area entry
            if not isinstance(item, dict) or \
                    not isinstance(item.get('id'), int) or \
                    not isinstance(item.get('st'), int):
                continue

            # '!' marks an area that isn't in use
            name = item.get('na') if isinstance(item.get('na'), str) else ''
            if name == '!':
                continue

            bank = item['id']
            area = self.areas.setdefault(bank, {'bank': bank})

            # The sequence moves whenever the area's status bits change
            if area.get('bank_state') != item['st']:
                area['sequence'] = UltraSync.next_sequence(
                    area.get('sequence', 0))

            area.update({
                'name': name.strip() or 'Area {}'.format(bank + 1),
                'bank_state': item['st'],
            })

        return self.process_areas()

    def uc331_process_areas(self):
        """
        Process our NX-596 (UC331) area information
        """
        # Each area's bank_state holds the status bits the panel sent
        for area in self.areas.values():
            st = area['bank_state']

            # The first status bit set, in priority order, gives the text
            status = next(
                (text for bit, text in UC331_AREA_STATUS if st & bit),
                AreaStatus.READY)

            # Priority, the lower, the higher it is; 6 being the lowest
            if st & (UC331AreaState.ALARMED | UC331AreaState.FIRE):
                priority = 1

            elif st & (UC331AreaState.ZONE_TROUBLE |
                       UC331AreaState.ZONE_TAMPER |
                       UC331AreaState.ZONE_LOW_BATT |
                       UC331AreaState.ZONE_LOST):
                priority = 2

            elif st & (UC331AreaState.ZONE_BYPASSED | UC331AreaState.STAY):
                priority = 3

            elif st & UC331AreaState.AWAY:
                priority = 4

            elif st & UC331AreaState.READY:
                priority = 5

            else:
                priority = 6

            # Armed Away is "armed" and Armed Stay is "partial", the same
            # names the other panels use
            area.update({
                'priority': priority,
                'states': {
                    'armed': bool(st & UC331AreaState.AWAY),
                    'partial': bool(st & UC331AreaState.STAY),
                    'chime': bool(st & UC331AreaState.CHIME),
                    'exit1': bool(st & UC331AreaState.EXIT_1),
                    'exit2': bool(st & UC331AreaState.EXIT_2),
                },
                'status': status,
            })

        return True

    def _uc331_store_zones(self, reply):
        """Stores the zones from an NX-596 ZONES_GET reply."""
        # The panel's own page reads a plain list of zones, each one with
        # an id (0 is Zone 1), a name (na) and its status bits (st).  A
        # list inside a "zones" entry is read the same way.
        items = reply.get('zones') if isinstance(reply, dict) else reply
        if not isinstance(items, list):
            logger.error('Unexpected zone reply from {}'.format(self.host))
            return False

        for item in items:
            # Skip anything that isn't a complete zone entry
            if not isinstance(item, dict) or \
                    not isinstance(item.get('id'), int) or \
                    not isinstance(item.get('st'), int):
                continue

            # '!' marks a zone that isn't in use
            name = item.get('na') if isinstance(item.get('na'), str) else ''
            if name == '!':
                continue

            bank = item['id']
            zone = self.zones.setdefault(bank, {'bank': bank})

            # The sequence moves whenever the zone's status bits change
            if zone.get('bank_state') != item['st']:
                zone['sequence'] = UltraSync.next_sequence(
                    zone.get('sequence', 0))

            zone.update({
                'name': name.strip() or 'Sensor {}'.format(bank + 1),
                'bank_state': item['st'],
            })

        return self.process_zones()

    def uc331_process_zones(self):
        """
        Process our NX-596 (UC331) zone/sensor information
        """
        # Each zone's bank_state holds the status bits the panel sent
        for zone in self.zones.values():
            st = zone['bank_state']

            # The first status bit set, in priority order, gives the text
            status = next(
                (text for bit, text in UC331_ZONE_STATUS if st & bit),
                ZoneStatus.READY)

            # Priority, the lower, the higher it is; 5 being the lowest.
            # The colours follow the panel's own zone page.
            if st & UC331ZoneState.ALARM:
                # red
                priority = 1

            elif st & (UC331ZoneState.TROUBLE | UC331ZoneState.TAMPER |
                       UC331ZoneState.LOW_BATT):
                # blue
                priority = 2

            elif st & UC331ZoneState.FAULT:
                # grey
                priority = 4

            elif st & UC331ZoneState.BYPASS:
                # yellow
                priority = 3

            else:
                priority = 5

            zone.update({
                'priority': priority,
                'states': {
                    'fault': bool(st & UC331ZoneState.FAULT),
                    'bypass': bool(st & UC331ZoneState.BYPASS),
                    'chime': bool(st & UC331ZoneState.CHIME),
                    'trouble': bool(st & UC331ZoneState.TROUBLE),
                    'tamper': bool(st & UC331ZoneState.TAMPER),
                    'low_battery': bool(st & UC331ZoneState.LOW_BATT),
                    'alarm': bool(st & UC331ZoneState.ALARM),
                },
                'status': status,
            })

        return True

    def _uc331_debug_dump(self, path, mode=0o755, compress=False,
                          progress=None):
        """
        Saves what an NX-596 (UC331) panel sends back, for debugging
        """
        # Only reads the panel's own pages make are sent.  Requests that
        # return PINs or settings (CONFIG_GET, USERS_GET) are left out on
        # purpose.
        reads = (
            ('areas', UC331Command.AREAS_GET, None),
            ('zones', UC331Command.ZONES_GET, None),
            ('session_poll', UC331Command.SESSION_POLL, None),

            # The newest 20 events, the way the History page asks for them
            ('events', UC331Command.EVLOG_GET_PREV,
             {'of': 0, 'nm': 20, 'ft': 0}),
        )

        # The files to save, as (file name, bytes)
        files = []

        # The login reply, with this user's PIN taken out in case the
        # panel repeats it back
        page = self.__uc331_login_page or ''
        if self.pin:
            page = re.sub(
                r'([\'"]){}\1'.format(re.escape(str(self.pin))),
                r'\g<1>0000\g<1>', page)

        files.append(('login.cgi.htm', page.encode(self.panel_encoding)))

        progress_ratio = 100.0 / len(reads)
        progress_track = 0.0

        for name, command, data in reads:
            request = self._uc331_post(command, data=data)
            if request is None or request.status_code != requests.codes.ok:
                logger.error('Failed to capture {}'.format(name))

            else:
                # The reply exactly as the panel sent it
                files.append(('{}.msgpack'.format(name), request.content))

                try:
                    # The same reply as readable text, so it can be
                    # checked for names before it is shared
                    files.append(('{}.json'.format(name), json.dumps(
                        UltraSync._uc331_unpack(request.content), indent=2,
                        ensure_ascii=False, default=repr).encode('utf-8')))

                except ValueError as e:
                    # Only the raw reply is kept
                    logger.debug('MessagePack exception: {}'.format(e))

            if progress:
                progress.update(progress_ratio)
                progress_track += progress_ratio

        # The scripts the login page loads (main.js and friends) hold the
        # request numbers for this firmware.  Addresses with ".." or ":"
        # are skipped, so nothing is read from elsewhere or saved outside
        # the dump.
        scripts = []
        for script in re.findall(r'script src=[\'"]([^\'"]+\.js)[\'"]', page):
            script = script.lstrip('/')
            if '..' in script or ':' in script or script in scripts:
                continue

            scripts.append(script)
            response = self.__get(
                '/{}'.format(script), method='GET', auth_on_fail=False)
            if response:
                files.append((script, response.encode(self.panel_encoding)))

        if compress:
            with ZipFile('{}.zip'.format(path), 'w') as myzip:
                for name, content in files:
                    myzip.writestr(
                        os.path.join(os.path.basename(path), name), content)

        else:
            for name, content in files:
                # Scripts keep their folders inside the dump directory
                to_file = os.path.join(path, name)
                os.makedirs(
                    os.path.dirname(to_file), mode=mode, exist_ok=True)

                with open(to_file, 'wb') as fp:
                    fp.write(content)

        if progress:
            # Fill whatever is left of the progress bar
            progress.update(100.001 - progress_track)

    def __get(self, path, payload=None, rtype=HubResponseType.RAW,
              method='POST', auth_on_fail=True):
        """
        HTTP POST wrapper for interfacing with our panel
        """

        headers = {
            'Referer': 'http://{}/login.htm'.format(self.host),
            'User-Agent': self.user_agent
        }

        if payload is None:
            # Our default session
            payload = {
                'sess': self.session_id,
            }

        # Prepare our URL
        url = '{}{}'.format(self.url, path)

        logger.trace('{} {} Request to {}'.format(rtype.upper(), method, url))

        request = None

        try:
            if method == 'POST':
                # Make our POST request
                request = self.session.post(
                    url, data=payload, auth=self.auth, headers=headers,
                    verify=self.verify, timeout=self.timeout,
                    allow_redirects=False)

            else:
                # Make our request
                request = self.session.get(
                    url, data=payload, auth=self.auth, headers=headers,
                    verify=self.verify, timeout=self.timeout,
                    allow_redirects=False)

            logger.trace('URL: {}, status_code: {}'.format(
                url, request.status_code))
            logger.trace('URL: {}, response:\n{}'.format(
                url, request.content.decode(self.panel_encoding)))

        except requests.exceptions.ReadTimeout:
            logger.error('Connection read timeout')

        except requests.exceptions.ConnectTimeout:
            logger.error('Connection timeout')

        except requests.exceptions.ConnectionError:
            logger.error('Connection error')

        if auth_on_fail and (
                request is None or
                request.status_code == requests.codes.found):
            # A redirect implies that we were logged out
            # we also treat flat out failed connections as a logout
            # and attempt one more time...

            if not self.login():
                # We couldn't get back in; now we're definiely done
                return False

            # Recursively try our query again...

            if 'sess' in payload:
                # Update our session id
                payload['sess'] = self.session_id

            return self.__get(
                path, payload=payload, rtype=rtype, method=method,
                auth_on_fail=False)

        if not request or request.status_code != requests.codes.ok:
            logger.error('Failed to query {}'.format(url))
            return None

        # Our response object
        response = None

        if rtype is HubResponseType.JSON:
            try:
                response = json.loads(
                    request.content.decode(self.panel_encoding))

            except (AttributeError, TypeError, ValueError):
                # ValueError = request.content is Unparsable
                # TypeError = request.content is None
                # AttributeError = r is None
                logger.error(
                    'Failed to receive JSON response from {}'
                    .format(url))

        elif rtype is HubResponseType.XML:
            try:
                response = ET.fromstring(
                    request.content.decode(self.panel_encoding))

            except ParseError:
                logger.error(
                    'Failed to receive XML response from {}'
                    .format(url))

        else:
            response = request.content.decode(self.panel_encoding)

        # Return our results
        return response

    @staticmethod
    def next_sequence(last):
        """
        Returns a rotating sequence number (used for tracking changes that
        occur with zone/sensor data)
        """
        if last < 256:
            return last + 1

        # Zero is only used for disabled devices; start sequence at 1
        return 1
