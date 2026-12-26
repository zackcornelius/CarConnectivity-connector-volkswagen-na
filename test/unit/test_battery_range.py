"""The range of a battery electric vehicle comes from its battery status.

The vehicle status (``/rvs/v1/vehicle/<id>``) and the battery status of the charge summary
(``/ev/v1/vehicle/<id>/charge/summary``) each carry a range. The car and the myVW app show the one from the battery
status; the one in the vehicle status can be stale (the ID. Buzz below reported the same 243 km for six months, at any
state of charge). The payloads are trimmed copies of what a 2025 ID. Buzz and a 2024 Atlas return on the Canadian
endpoint.
"""

import copy
import unittest
from unittest import mock

from carconnectivity.carconnectivity import CarConnectivity
from carconnectivity.errors import APIError
from carconnectivity.units import Length

from carconnectivity_connectors.volkswagen_na.connector import Connector
from carconnectivity_connectors.volkswagen_na.vehicle import VolkswagenNAVehicle

VIN = "WVGTESTVIN0000001"
UUID = "00000000-0000-0000-0000-000000000001"

VEHICLE_STATUS_EV = {
    "clampState": "OFF",
    "clampStateTimestamp": 1798234951629,
    "currentMileage": 25370,
    "exteriorStatus": {
        "doorLockStatus": {
            "doorLockStatusTimestamp": 1798234951786,
            "frontLeft": "LOCKED",
            "frontRight": "LOCKED",
            "rearLeft": "LOCKED",
            "rearRight": "LOCKED",
        },
        "doorStatus": {
            "doorStatusTimestamp": 1798234951786,
            "frontLeft": "CLOSED",
            "frontRight": "CLOSED",
            "hood": "CLOSED",
            "rearLeft": "CLOSED",
            "rearRight": "CLOSED",
            "trunk": "CLOSED",
        },
        "lightStatus": {"parking": "OFF"},
        "secure": "SECURE",
        "windowStatus": {"frontLeft": "CLOSED", "frontRight": "CLOSED", "rearLeft": "CLOSED", "rearRight": "CLOSED", "windowStatusTimestamp": 1798234951783},
    },
    "lockStatus": "LOCKED",
    "platform": "MEB",
    "powerStatus": {"cruiseRange": 243, "cruiseRangeFirst": 243, "cruiseRangeUnits": "KM", "fuelPercentRemaining": 0},
    "timestamp": 1798234951786,
}

VEHICLE_STATUS_COMBUSTION = dict(
    copy.deepcopy(VEHICLE_STATUS_EV),
    platform="MQB",
    powerStatus={"cruiseRange": 150, "cruiseRangeFirst": 150, "cruiseRangeUnits": "KM", "fuelPercentRemaining": 24},
)

CLIMATE_SUMMARY = {
    "carCapturedTimestamp": 1798247336000,
    "climateSettings": {
        "carCapturedTimestamp": 1798247336000,
        "climatizationWithoutExternalPower": True,
        "status": "SUCCESS",
        "targetTemperature": {"measurementState": "valid", "temperature": 77.0, "unit": "fahrenheit"},
    },
    "climateStatusReport": {"carCapturedTimestamp": 1798247336000, "climateStatusInd": "off", "remainingClimatizationTimeMin": 0, "status": "SUCCESS"},
}

CHARGE_SUMMARY = {
    "batteryStatus": {
        "batterySOCChanged": False,
        "carCapturedTimestamp": 1798234962000,
        "cruisingRange": {"engineType": "electric", "range": 221},
        "currentSOCPct": 71,
        "status": "SUCCESS",
        "targetSOCPct": 80,
    },
    "carCapturedTimestamp": 1798234962000,
    "chargeSettings": {
        "autoUnlockPlugWhenCharged": "permanent",
        "carCapturedTimestamp": 1798234961000,
        "maxChargingCurrent": "max",
        "status": "SUCCESS",
        "targetSOCPercentage": 80,
    },
    "chargingStatus": {
        "carCapturedTimestamp": 1798234962000,
        "chargePower": 0,
        "chargeType": "invalid",
        "currentChargeState": "notReadyForCharging",
        "status": "SUCCESS",
    },
    "plugStatus": {
        "carCapturedTimestamp": 1798234960000,
        "infrastructureState": "unavailable",
        "plugConnectionState": "disconnected",
        "plugLockState": "unlocked",
        "status": "SUCCESS",
    },
}


class Harness:
    """A connector whose API answers come from the dictionaries above instead of the network."""

    def __init__(self, vehicle_status=None, charge_summary=None):
        self.vehicle_status = copy.deepcopy(VEHICLE_STATUS_EV if vehicle_status is None else vehicle_status)
        self.climate_summary = copy.deepcopy(CLIMATE_SUMMARY)
        self.charge_summary = copy.deepcopy(CHARGE_SUMMARY if charge_summary is None else charge_summary)
        self.climate_summary_error = None  # raised instead of answering: the update ends before the charge summary
        self.charge_summary_error = None
        self.published = []  # every range the connector wrote, in order

        # CarConnectivity asks an NTP server for the time when it starts: keep the tests off the network.
        with mock.patch("carconnectivity.carconnectivity.ntp_time_delta", return_value=None):
            self.car_connectivity = CarConnectivity(config={"carConnectivity": {"connectors": [], "plugins": []}})
        # Placeholder credentials: the tests never log in.
        config = {"username": "user", "password": "none", "interval": 600}  # nosec B105
        self.connector = Connector("volkswagen_na", self.car_connectivity, config)
        self.connector._fetch_data = self._fetch_data  # pylint: disable=protected-access
        setattr(self.connector, "_Connector__do_spin", lambda vehicle: "token")

        vehicle = VolkswagenNAVehicle(vin=VIN, garage=self.car_connectivity.garage, managing_connector=self.connector)
        vehicle.uuid._set_value(UUID)  # pylint: disable=protected-access
        self.car_connectivity.garage.add_vehicle(VIN, vehicle)

        update_float = self.connector.update_float

        def recording_update_float(attribute, value, captured_at=None, unit=None):
            if attribute.name == "range":
                self.published.append(value)
            update_float(attribute, value, captured_at, unit=unit)

        self.connector.update_float = recording_update_float

    def _fetch_data(self, url, session, **_):
        if url.endswith("/climate/summary"):
            if self.climate_summary_error is not None:
                raise self.climate_summary_error
            return {"data": copy.deepcopy(self.climate_summary)}
        if url.endswith("/charge/summary"):
            if self.charge_summary_error is not None:
                raise self.charge_summary_error
            return {"data": copy.deepcopy(self.charge_summary)}
        return {"data": copy.deepcopy(self.vehicle_status)}

    @property
    def vehicle(self):
        return self.car_connectivity.garage.get_vehicle(VIN)

    def poll(self):
        self.connector.fetch_vehicle_status(self.vehicle)
        return self.vehicle.drives.drives["primary"]


class BatteryRangeTests(unittest.TestCase):
    def test_range_comes_from_the_battery_status(self):
        harness = Harness()
        drive = harness.poll()
        self.assertEqual(drive.range.value, 221)
        self.assertEqual(drive.range.unit, Length.KM)
        self.assertEqual(harness.vehicle.drives.total_range.value, 221)
        self.assertEqual(drive.level.value, 71)

    def test_vehicle_status_range_is_never_published_in_between(self):
        harness = Harness()
        for _ in range(3):
            harness.poll()
        self.assertEqual(set(harness.published), {221})

    def test_range_follows_the_battery_status(self):
        harness = Harness()
        harness.poll()
        harness.charge_summary["batteryStatus"]["cruisingRange"]["range"] = 198
        drive = harness.poll()
        self.assertEqual(drive.range.value, 198)
        self.assertEqual(harness.vehicle.drives.total_range.value, 198)

    def test_falls_back_to_the_vehicle_status_without_a_battery_range(self):
        for battery_status in ({"carCapturedTimestamp": 1798234962000, "currentSOCPct": 71}, None):
            charge_summary = copy.deepcopy(CHARGE_SUMMARY)
            charge_summary["batteryStatus"] = battery_status
            harness = Harness(charge_summary=charge_summary)
            self.assertEqual(harness.poll().range.value, 243)
            self.assertEqual(harness.poll().range.value, 243)
            self.assertEqual(harness.vehicle.drives.total_range.value, 243)

    def test_battery_status_takes_over_once_it_has_a_range(self):
        charge_summary = copy.deepcopy(CHARGE_SUMMARY)
        del charge_summary["batteryStatus"]["cruisingRange"]
        harness = Harness(charge_summary=charge_summary)
        self.assertEqual(harness.poll().range.value, 243)
        harness.charge_summary = copy.deepcopy(CHARGE_SUMMARY)
        self.assertEqual(harness.poll().range.value, 221)
        self.assertEqual(harness.poll().range.value, 221)
        self.assertEqual(harness.published, [243, 221, 221])  # the vehicle status range is not written again

    def test_battery_range_is_kept_when_the_battery_status_loses_it(self):
        for battery_status in ({"carCapturedTimestamp": 1798234962000, "currentSOCPct": 70}, None):
            harness = Harness()
            harness.poll()
            harness.charge_summary["batteryStatus"] = battery_status
            self.assertEqual(harness.poll().range.value, 221)
            self.assertEqual(harness.vehicle.drives.total_range.value, 221)
            self.assertEqual(set(harness.published), {221})

    def test_failed_battery_status_keeps_the_last_good_range(self):
        harness = Harness()
        harness.poll()
        harness.charge_summary["batteryStatus"].update(status="FAILURE", cruisingRange={"engineType": "electric", "range": 0})
        self.assertEqual(harness.poll().range.value, 221)
        self.assertEqual(set(harness.published), {221})

    def test_failed_battery_status_is_no_range_for_a_new_vehicle(self):
        charge_summary = copy.deepcopy(CHARGE_SUMMARY)
        charge_summary["batteryStatus"].update(status="FAILURE", cruisingRange={"engineType": "electric", "range": 0})
        harness = Harness(charge_summary=charge_summary)
        self.assertEqual(harness.poll().range.value, 243)
        harness.charge_summary = copy.deepcopy(CHARGE_SUMMARY)
        self.assertEqual(harness.poll().range.value, 221)

    def test_battery_range_is_kept_while_the_charge_summary_fails(self):
        harness = Harness()
        harness.poll()
        harness.charge_summary_error = APIError("charge summary unavailable")
        for _ in range(3):
            with self.assertRaises(APIError):
                harness.poll()
            self.assertEqual(harness.vehicle.drives.drives["primary"].range.value, 221)
        harness.charge_summary_error = None
        harness.charge_summary["batteryStatus"]["cruisingRange"]["range"] = 198
        self.assertEqual(harness.poll().range.value, 198)
        self.assertEqual(harness.published, [221, 198])

    def test_interrupted_update_never_publishes_the_vehicle_status_range(self):
        # An update that ends before the charge summary (here: the climate summary fails) must not let the stale range
        # through, neither on the first update after the start nor later.
        harness = Harness()
        harness.climate_summary_error = APIError("climate summary unavailable")
        for _ in range(2):
            with self.assertRaises(APIError):
                harness.poll()
            self.assertIsNone(harness.vehicle.drives.drives["primary"].range.value)
        harness.climate_summary_error = None
        self.assertEqual(harness.poll().range.value, 221)
        harness.climate_summary_error = APIError("climate summary unavailable")
        for _ in range(2):
            with self.assertRaises(APIError):
                harness.poll()
        harness.climate_summary_error = None
        self.assertEqual(harness.poll().range.value, 221)
        self.assertEqual(set(harness.published), {221})

    def test_combustion_vehicle_still_uses_the_vehicle_status(self):
        harness = Harness(vehicle_status=VEHICLE_STATUS_COMBUSTION)
        drive = harness.poll()
        self.assertEqual(drive.range.value, 150)
        self.assertEqual(harness.vehicle.drives.total_range.value, 150)
        self.assertEqual(drive.level.value, 24)


if __name__ == "__main__":
    unittest.main()
