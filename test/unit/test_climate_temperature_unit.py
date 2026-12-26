"""A Celsius market reads and writes the climate target temperature in Celsius.

VW translates the target temperature between Celsius and Fahrenheit with its own table, one degree Fahrenheit per
half degree Celsius. The same car, asked twice in a row (2025 ID. Buzz, Canadian endpoint)::

    GET .../climate/summary                    -> {"temperature": 77.0, "unit": "fahrenheit"}
    GET .../climate/summary?tempUnit=celsius   -> {"temperature": 24.5, "unit": "celsius"}

Converted with the exact formula, 77 °F reads as 25.0 °C where VW's Celsius view and the myVW app say 24.5, and a
request for 23 °C goes out as 73.5 °F, which is not a step of that table.
"""

import copy
import json
import unittest
from unittest import mock

from carconnectivity.carconnectivity import CarConnectivity
from carconnectivity.units import Temperature

from carconnectivity_connectors.volkswagen_na.connector import Connector
from carconnectivity_connectors.volkswagen_na.vehicle import VolkswagenNAVehicle

VIN = "WVGTESTVIN0000001"
UUID = "00000000-0000-0000-0000-000000000001"

VEHICLE_STATUS = {
    "currentMileage": 25370,
    "platform": "MEB",
    "powerStatus": {"cruiseRange": 243, "cruiseRangeFirst": 243, "cruiseRangeUnits": "KM", "fuelPercentRemaining": 0},
    "timestamp": 1798234951786,
}


def climate_summary(temperature, unit):
    return {
        "carCapturedTimestamp": 1798247336000,
        "climateSettings": {
            "backendCapturedTimestamp": 1798247336000,
            "carCapturedTimestamp": 1798247336000,
            "climatizationElementSettings": {
                "climatizationAtUnlock": True,
                "mirrorHeatingEnabled": True,
                "zoneFrontLeftEnabled": True,
                "zoneFrontRightEnabled": False,
                "zoneRearLeftEnabled": False,
                "zoneRearRightEnabled": False,
            },
            "climatizationWithoutExternalPower": True,
            "status": "SUCCESS",
            "targetTemperature": {"measurementState": "valid", "temperature": temperature, "unit": unit},
        },
        "climateStatusReport": {"carCapturedTimestamp": 1798248179000, "climateStatusInd": "off", "remainingClimatizationTimeMin": 0, "status": "SUCCESS"},
    }


CHARGE_SUMMARY = {
    "batteryStatus": {
        "carCapturedTimestamp": 1798234962000,
        "cruisingRange": {"engineType": "electric", "range": 221},
        "currentSOCPct": 71,
        "status": "SUCCESS",
    },
    "carCapturedTimestamp": 1798234962000,
}


class FakeResponse:
    status_code = 200
    text = "{}"


class FakeSession:
    """Stands in for the logged-in session: records the settings changes instead of sending them."""

    def __init__(self):
        self.puts = []

    def put(self, url, data=None, **_):
        self.puts.append((url, json.loads(data)))
        return FakeResponse()


class Harness:
    """A connector for one electric vehicle whose API answers are the two real ones quoted above."""

    def __init__(self, country=None):
        self.urls = []
        with mock.patch("carconnectivity.carconnectivity.ntp_time_delta", return_value=None):
            self.car_connectivity = CarConnectivity(config={"carConnectivity": {"connectors": [], "plugins": []}})
        # Placeholder credentials: the tests never log in.
        config = {"username": "user", "password": "none", "interval": 600}  # nosec B105
        if country is not None:
            config["country"] = country
        self.connector = Connector("volkswagen_na", self.car_connectivity, config)
        self.connector._fetch_data = self._fetch_data  # pylint: disable=protected-access
        self.connector.session = FakeSession()
        setattr(self.connector, "_Connector__do_spin", lambda vehicle: "token")

        vehicle = VolkswagenNAVehicle(vin=VIN, garage=self.car_connectivity.garage, managing_connector=self.connector)
        vehicle.uuid._set_value(UUID)  # pylint: disable=protected-access
        self.car_connectivity.garage.add_vehicle(VIN, vehicle)

    def _fetch_data(self, url, session, **_):
        self.urls.append(url)
        if "/climate/summary" in url:
            if url.endswith("?tempUnit=celsius"):
                return {"data": climate_summary(24.5, "celsius")}
            return {"data": climate_summary(77.0, "fahrenheit")}
        if "/charge/summary" in url:
            return {"data": copy.deepcopy(CHARGE_SUMMARY)}
        return {"data": copy.deepcopy(VEHICLE_STATUS)}

    @property
    def settings(self):
        return self.car_connectivity.garage.get_vehicle(VIN).climatization.settings

    def poll(self):
        self.connector.fetch_vehicle_status(self.car_connectivity.garage.get_vehicle(VIN))
        return self.settings

    def climate_url(self):
        return [u for u in self.urls if "/climate/summary" in u][-1]


class ClimateTemperatureUnitTests(unittest.TestCase):
    def test_canada_reads_the_target_temperature_in_celsius(self):
        harness = Harness(country="ca")
        settings = harness.poll()
        self.assertTrue(harness.climate_url().endswith("/climate/summary?tempUnit=celsius"))
        self.assertEqual(settings.target_temperature.value, 24.5)  # what the car has, not 25.0
        self.assertEqual(settings.target_temperature.unit, Temperature.C)
        self.assertEqual(settings.unit_in_car, Temperature.C)

    def test_canada_writes_the_target_temperature_in_celsius(self):
        harness = Harness(country="CA")
        settings = harness.poll()
        settings.target_temperature.value = 23.0
        url, body = harness.connector.session.puts[-1]
        self.assertTrue(url.endswith("/pretripclimate/settings?tempUnit=celsius"))
        self.assertEqual(body["targetTemperature"], {"temperature": 23.0, "measurementState": "valid", "unit": "celsius"})
        self.assertEqual(body["climatizationWithoutExternalPower"], True)

    def test_canada_keeps_half_degree_steps(self):
        harness = Harness(country="ca")
        settings = harness.poll()
        for asked, sent in ((22.5, 22.5), (22.4, 22.5), (23.2, 23.0), (16, 16.0), (29.5, 29.5)):
            settings.target_temperature.value = asked
            self.assertEqual(harness.connector.session.puts[-1][1]["targetTemperature"]["temperature"], sent)

    def test_other_markets_are_unchanged(self):
        harness = Harness()
        settings = harness.poll()
        self.assertTrue(harness.climate_url().endswith("/climate/summary"))
        self.assertEqual(settings.target_temperature.value, 25.0)  # 77 °F by the exact formula, as before
        self.assertEqual(settings.unit_in_car, Temperature.F)
        settings.target_temperature.value = 25.0
        url, body = harness.connector.session.puts[-1]
        self.assertTrue(url.endswith("/pretripclimate/settings?tempUnit=fahrenheit"))
        self.assertEqual(body["targetTemperature"], {"temperature": 77.0, "measurementState": "valid", "unit": "fahrenheit"})


if __name__ == "__main__":
    unittest.main()
