import unittest
from unittest.mock import Mock, patch

import requests

from lightshow.devices.moving_head.device import (
    MovingHead,
    MovingHeadRuntime,
    MovingHeadSettings,
)


def firmware_config():
    return {
        "ports": {"http": 80, "udp": 6455},
        "limits": {
            "servo": {
                "min_angle": 10,
                "max_angle": 170,
                "min_pulse_us": 500,
                "max_pulse_us": 2500,
            },
            "led": {"max_value": 255},
        },
        "pins": {
            "top_servo": 12,
            "base_servo": 14,
            "led_r": 25,
            "led_g": 26,
            "led_b": 27,
        },
    }


class MovingHeadFirmwareTests(unittest.TestCase):
    def setUp(self):
        self.device = object.__new__(MovingHead)
        self.device.config = MovingHeadSettings(id="test", ip="192.0.2.1")
        self.device.runtime = MovingHeadRuntime()
        self.device.logger = Mock()
        self.device.controller = Mock()
        self.device.socket = None

    @patch("lightshow.devices.moving_head.device.socket.socket")
    @patch("lightshow.devices.moving_head.device.requests.get")
    def test_connection_uses_and_displays_firmware_configuration(self, get, socket):
        get.return_value.json.return_value = firmware_config()
        self.device.connect_socket()
        get.assert_called_once_with("http://192.0.2.1:80/config", timeout=5)
        self.assertEqual(self.device.addr, ("192.0.2.1", 6455))
        self.assertEqual(self.device.runtime.max_angle, 170)
        self.assertEqual(self.device.runtime.led_b_pin, 27)
        self.device.send_message("bS=90;r=1;g=2;b=3")
        socket.return_value.sendto.assert_called_once_with(
            b"1;bS=90;r=1;g=2;b=3", ("192.0.2.1", 6455)
        )
        self.assertNotIn("udp_port", MovingHeadSettings.model_fields)

    @patch("lightshow.devices.moving_head.device.requests.get")
    def test_invalid_configuration_does_not_replace_runtime_values(self, get):
        config = firmware_config()
        config["ports"]["udp"] = 0
        get.return_value.json.return_value = config
        self.device.runtime.udp_port = 1234
        self.assertFalse(self.device.test_connection())
        self.assertEqual(self.device.runtime.udp_port, 1234)

    @patch("lightshow.devices.moving_head.device.requests.get")
    def test_request_failure_is_not_a_connection(self, get):
        get.side_effect = requests.ConnectionError("offline")
        self.assertFalse(self.device.test_connection())


if __name__ == "__main__":
    unittest.main()
