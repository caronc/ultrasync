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


class NX595EVendor(object):
    """
    Defines the possible NX-595E vendors.  This greatly affects how the
    control panel is parsed
    """

    # A new panel type added here also needs an entry in NX595E_VENDORS and
    # NX595E_VENDOR_NAMES below.

    # Interlogix ZeroWire UltraSync
    ZEROWIRE = 'zerowire'

    # ComNav UltraSync
    COMNAV = 'comnav'

    # xGen UltraSync
    XGEN = 'xgen'

    # xGen8 UltraSync
    XGEN8 = 'xgen8'

    # NX-596 (UC331) UltraSync.  Its newer web page sends MessagePack
    # requests to /data.json instead of using the classic pages.
    UC331 = 'uc331'


# Every panel type this library knows how to talk to
NX595E_VENDORS = (
    NX595EVendor.ZEROWIRE,
    NX595EVendor.COMNAV,
    NX595EVendor.XGEN,
    NX595EVendor.XGEN8,
    NX595EVendor.UC331,
)

# The name of each panel type as people know it, for showing to users (for
# example as the model in Home Assistant).
NX595E_VENDOR_NAMES = {
    NX595EVendor.ZEROWIRE: 'ZeroWire',
    NX595EVendor.COMNAV: 'ComNav',
    NX595EVendor.XGEN: 'xGen',
    NX595EVendor.XGEN8: 'xGen8',
    NX595EVendor.UC331: 'NX-596',
}


class UC331Command(object):
    """
    NX-596 (UC331) request numbers, from the panel's own main.js
    """

    AREAS_GET = 0
    AREAS_SET = 1
    ZONES_GET = 2
    ZONES_SET = 3
    SESSION_POLL = 15
    LOGOUT = 16

    # Reads the event history, newest first
    EVLOG_GET_PREV = 20


class UC331AreaFunction(object):
    """
    NX-596 (UC331) area commands, sent with an AREAS_SET request
    """

    AWAY = 0
    STAY = 1
    DISARM = 2
    CHIME_ON = 3
    CHIME_OFF = 4


class UC331ZoneFunction(object):
    """
    NX-596 (UC331) zone commands, sent with a ZONES_SET request
    """

    BYPASS = 0
    UNBYPASS = 1


class UC331AreaState(object):
    """
    NX-596 (UC331) area status bits, from the panel's own main.js
    """

    AWAY = 1
    STAY = 2
    CHIME = 8
    READY = 16
    ALARMED = 32
    ZONE_BYPASSED = 64
    ZONE_TROUBLE = 128
    ZONE_FAULT = 256
    ZONE_TAMPER = 512
    ZONE_LOW_BATT = 1024
    ZONE_LOST = 2048
    FIRE = 4096
    FIRE_TROUBLE = 8192
    EXIT_1 = 16384
    EXIT_2 = 32768
    ENTRY = 65536


class UC331ZoneState(object):
    """
    NX-596 (UC331) zone status bits, from the panel's own main.js
    """

    FAULT = 1
    BYPASS = 2
    CHIME = 4
    TROUBLE = 8
    TAMPER = 16
    LOW_BATT = 32
    ALARM = 64


# The status text of an NX-596 area.  The first bit set, read from the top
# down, wins.  An area with none of them set is Ready.  The order follows
# the other panels (alarms, then delays, then the arm mode).
UC331_AREA_STATUS = (
    (UC331AreaState.FIRE, 'Fire Alarm'),
    (UC331AreaState.ALARMED, 'Burglar Alarm'),
    (UC331AreaState.EXIT_1, 'Exit Delay 1'),
    (UC331AreaState.EXIT_2, 'Exit Delay 2'),
    (UC331AreaState.ENTRY, 'Entry Delay'),
    (UC331AreaState.AWAY, 'Armed Away'),
    (UC331AreaState.STAY, 'Armed Stay'),
    (UC331AreaState.ZONE_BYPASSED, 'Sensor Bypass'),
    (UC331AreaState.ZONE_TROUBLE, 'Sensor Trouble'),
    (UC331AreaState.ZONE_TAMPER, 'Sensor Tamper'),
    (UC331AreaState.ZONE_LOW_BATT, 'Sensor Low Battery'),
    (UC331AreaState.ZONE_LOST, 'Sensor Supervision'),
    (UC331AreaState.FIRE_TROUBLE, 'Fire Trouble'),
    (UC331AreaState.ZONE_FAULT, 'Not Ready'),
)

# The status text of an NX-596 zone, read the same way.  A zone with none
# of them set is Ready.
UC331_ZONE_STATUS = (
    (UC331ZoneState.ALARM, 'Alarm'),
    (UC331ZoneState.TAMPER, 'Tamper'),
    (UC331ZoneState.TROUBLE, 'Trouble'),
    (UC331ZoneState.LOW_BATT, 'Low Battery'),
    (UC331ZoneState.FAULT, 'Not Ready'),
)


class XGZWPanelFunction(object):
    """
    Interlogix and and xGen ZeroWire Function Commands
    """

    AREA_DISARM = 0
    AREA_STAY = 1
    AREA_AWAY = 15

    # The panel's web page sends 10 to turn chime on and 11 to turn it off
    AREA_CHIME_ON = 10
    AREA_CHIME_OFF = 11


class CNPanelFunction(object):
    """
    ComNav Function Commands
    """

    AREA_CHIME_TOGGLE = 1
    AREA_FIRE = 5
    AREA_MEDICAL = 6
    AREA_PANIC = 7
    AREA_DISARM = 16
    AREA_AWAY = 17
    AREA_STAY = 18


class XGZWAreaBank(object):
    """
    Defines the Bank Identifiers for Interlogix xGen ZeroWire Area Queries

    By identifying the bank and breaking it down, it makes the code
    MUCH easier to read for others.  It also makes the code easier to
    debug down the road.

    This list has been purely generated through reverse engineering the
    information available to me using the existing Ultrasync Alarm Panel
    interface.

    """

    # The named banks come from the panel's own status.js.  Its
    # areaStatesByte list says where each status label (Ready, Fire Alarm,
    # ...) is read from, and its updateArea() reads the walk test bank.
    READY = 0
    UNKWN_01 = 1
    PARTIAL = 2
    ARMED = 3
    EXIT_MODE01 = 4
    EXIT_MODE02 = 5
    DELAY_ENTRY = 6
    INSTANT = 7

    # The alarm banks are not in the same order as on ComNav.
    ALARM_FIRE = 8
    ALARM_PANIC = 9
    ALARM_BURGLAR = 10
    ALARM_MEDICAL = 11
    UNKWN_12 = 12
    UNKWN_13 = 13
    UNKWN_14 = 14
    UNKWN_15 = 15
    UNKWN_16 = 16
    UNKWN_17 = 17
    CHIME = 18
    UNKWN_19 = 19
    UNKWN_20 = 20
    UNKWN_21 = 21
    UNKWN_22 = 22
    UNKWN_23 = 23
    UNKWN_24 = 24
    UNKWN_25 = 25
    NIGHT = 26
    WALK_TEST = 27
    UNKWN_28 = 28
    UNKWN_29 = 29
    UNKWN_30 = 30
    UNKWN_31 = 31
    SENSOR_BYPASS = 32
    SENSOR_TROUBLE = 33
    SENSOR_TAMPER = 34
    SENSOR_BATTERY = 35
    SENSOR_SUPERVISION = 36
    UNKWN_37 = 37


class CNAreaBank(object):
    """
    Defines the Bank Identifiers for ComNav Area Queries

    By identifying the bank and breaking it down, it makes the code
    MUCH easier to read for others.  It also makes the code easier to
    debug down the road.

    This list has been purely generated through reverse engineering the
    information available to me using the existing Ultrasync Alarm Panel
    interface.

    """

    # The named banks come from the panel's own area.htm and status.js.
    # Bank N holds the status shown with label N of its areaStates list.
    ARMED = 0
    PARTIAL = 1
    READY = 2
    ALARM_FIRE = 3
    ALARM_BURGLAR = 4
    ALARM_PANIC = 5
    ALARM_MEDICAL = 6
    EXIT_MODE01 = 7
    EXIT_MODE02 = 8
    DELAY_ENTRY = 9
    SENSOR_BYPASS = 10
    SENSOR_TROUBLE = 11
    SENSOR_TAMPER = 12
    SENSOR_BATTERY = 13
    SENSOR_SUPERVISION = 14
    CHIME = 15
    UNKWN_16 = 16


class AreaStatus(object):
    """
    Defines the possible panel display status messages
    """

    # All sensor are active; occupants are not present.
    ARMED_AWAY = 'Armed Away'

    # Alarm state when user is present in the home; only perimeter sensors
    # are activated.
    ARMED_STAY = 'Armed Stay'

    READY = 'Ready'

    ALARM_FIRE = 'Fire Alarm'
    ALARM_BURGLAR = 'Burglar Alarm'
    ALARM_PANIC = 'Panic Alarm'
    ALARM_MEDICAL = 'Medical Alarm'

    DELAY_EXIT_1 = 'Exit Delay 1'
    DELAY_EXIT_2 = 'Exit Delay 2'
    DELAY_ENTRY = 'Entry Delay'

    SENSOR_BYPASS = 'Sensor Bypass'
    SENSOR_TROUBLE = 'Sensor Trouble',
    SENSOR_TAMPER = 'Sensor Tamper',
    SENSOR_BATTERY = 'Sensor Low Battery',
    SENSOR_SUPERVISION = 'Sensor Supervision',

    NOT_READY = 'Not Ready'

    NOT_READY_FORCEABLE = 'Not Ready'

    DISARMED = 'Disarm'


AREA_STATES = (
    # These are intentially set and the order is very important
    # entries missing in this array but defined above is an intentional thing
    # These states are the same on both the ComNav and Interlogix systems
    AreaStatus.ARMED_AWAY,          # bank index 0
    AreaStatus.ARMED_STAY,          # bank index 1
    AreaStatus.READY,               # bank index 2

    AreaStatus.ALARM_FIRE,          # bank index 3
    AreaStatus.ALARM_BURGLAR,       # bank index 4
    AreaStatus.ALARM_PANIC,         # bank index 5
    AreaStatus.ALARM_MEDICAL,       # bank index 6

    AreaStatus.DELAY_EXIT_1,        # bank index 7
    AreaStatus.DELAY_EXIT_2,        # bank index 8
    AreaStatus.DELAY_ENTRY,         # bank index 9

    AreaStatus.SENSOR_BYPASS,       # bank index 10
    AreaStatus.SENSOR_TROUBLE,      # bank index 11
    AreaStatus.SENSOR_TAMPER,       # bank index 12
    AreaStatus.SENSOR_BATTERY,      # bank index 13
    AreaStatus.SENSOR_SUPERVISION,  # bank index 14

    # Last entry empty
    '',                             # bank index 15
)

AREA_STATUS_PROCESS_PRIORITY = (
    # The processing order of the area status messages. We prioritize them to
    # ease the on the logic used to determine which one should be displayed if
    # more then one is set.  The first matched entry when read from top down
    # is always used.  The index corresponds with the bank index defined above.

    3,   # AreaStatus.ALARM_FIRE
    4,   # AreaStatus.ALARM_BURGLAR
    5,   # AreaStatus.ALARM_PANIC
    6,   # AreaStatus.ALARM_MEDICAL

    7,   # AreaStatus.DELAY_EXIT_1
    8,   # AreaStatus.DELAY_EXIT_2
    9,   # AreaStatus.DELAY_ENTRY

    0,   # AreaStatus.ARMED_AWAY
    1,   # AreaStatus.ARMED_STAY

    10,  # AreaStatus.SENSOR_BYPASS
    11,  # AreaStatus.SENSOR_TROUBLE
    12,  # AreaStatus.SENSOR_TAMPER
    13,  # AreaStatus.SENSOR_BATTERY
    14,  # AreaStatus.SENSOR_SUPERVISION

    2,   # AreaStatus.READY

    # Last entry empty
    15,
)


class ZoneBank(object):
    """
    Defines the Bank Identifiers for Zone/Sensor Queries

    By identifying the bank and breaking it down, it makes the code
    MUCH easier to read for others.  It also makes the code easier to
    debug down the road.

    This list has been purely generated through reverse engineering the
    information available to me using the existing Ultrasync Alarm Panel
    interface.

    """

    UNKWN_00 = 0
    UNKWN_01 = 1
    UNKWN_02 = 2
    UNKWN_03 = 3
    UNKWN_04 = 4
    UNKWN_05 = 5
    UNKWN_06 = 6
    UNKWN_07 = 7
    UNKWN_08 = 8
    UNKWN_09 = 9
    UNKWN_10 = 10
    UNKWN_11 = 11
    UNKWN_12 = 12
    UNKWN_13 = 13

    # The following 4 bank ID's below are only available on the Interlogix
    # ZeroWire
    UNKWN_14 = 14
    UNKWN_15 = 15
    UNKWN_16 = 16
    BYPASS_DISABLED = 17


class ZoneStatus(object):
    """
    Defines the possible panel display zone/sensor status
    """

    READY = 'Ready'
    NOT_READY = 'Not Ready'


ZONE_STATES = (
    ZoneStatus.NOT_READY,
    'Tamper',
    'Trouble',
    '',
    'Inhibited',
    'Alarm',
    'Low Battery',
    'Supervision Fault',
    'Test Fail',
    '',
    'Entry Delay',
    '',
    'Test Active',
    'Activity Fail',
    'Antimask',
)


class AlarmScene(object):
    """
    Defines the different alarm panel states and/or macros
    """

    # All sensor are active; occupants are not present.
    AWAY = 'away'

    # Alarm state when user is present in the home; only perimeter sensors
    # are activated.
    STAY = 'stay'

    # Alarm system is disarmed
    DISARMED = 'disarm'

    # Alarm system is in fire alarm
    FIRE = 'fire'
    
    # Alarm system is in medical alarm
    MEDICAL = 'medical'    
    
    # Alarm system is in panic alarm
    PANIC = 'panic'

# A list of all valid alarm states used for validating
ALARM_SCENES = (
    AlarmScene.AWAY,
    AlarmScene.STAY,
    AlarmScene.DISARMED,
    AlarmScene.FIRE,
    AlarmScene.MEDICAL,
    AlarmScene.PANIC,
)


# The words a ComNav panel uses in its history text when it is set to a
# language other than English.  English is read without this table.
#  - time / date: the labels in front of the event's time and date.
#  - months: all 12 short month names (lower case), mapped to their
#    English name.
# To add a language, add an entry here and a test built from that panel's
# real history text.
HISTORY_LANGUAGES = {
    # Dutch (seen on an NX-595E).
    'nl': {
        'time': 'Tijd:',
        'date': 'Datum:',
        'months': {
            'jan': 'Jan',
            'feb': 'Feb',
            'mrt': 'Mar',
            'apr': 'Apr',
            'mei': 'May',
            'jun': 'Jun',
            'jul': 'Jul',
            'aug': 'Aug',
            'sep': 'Sep',
            'okt': 'Oct',
            'nov': 'Nov',
            'dec': 'Dec',
        },
    },
}
