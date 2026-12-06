import socket
import threading
import traceback

import requests

from lightshow.core.events import notifications
from lightshow.core.fields import (
    BoolField,
    IntField,
    RuntimeField,
    StrField,
    ValidationScheme,
)
from lightshow.core.logger import Logger
from lightshow.core.observable_model import ObservableModel
from lightshow.devices.device import (
    BaseDeviceSettings,
    OutputDevice,
)
from lightshow.devices.moving_head import MovingHeadController
from lightshow.devices.moving_head.commands import RGB, Command
from lightshow.devices.types import DeviceTypeName, PacketData, PacketStatus, PacketType

# TODO: Sync with other Device -> Mirror & Flip + Upload Firmware + Set GPIO


class MovingHeadSettings(BaseDeviceSettings):
    # Connection
    ip: str = StrField(
        "IP",
        "Connectivity",
        default="",
        placeholder="0.0.0.0",
        validation_scheme=ValidationScheme.IP,
        connected_readonly=True,
    )
    http_port: int = IntField(
        "HTTP Port",
        "Connectivity",
        default=80,
        min=1,
        max=65535,
        connected_readonly=True,
    )

    # Ranges
    min_base_angle: int = IntField(
        "Min Base Angle", category="Angles/Base", default=0, min=0, max=180
    )
    max_base_angle: int = IntField(
        "Max Base Angle", category="Angles/Base", default=180, min=0, max=180
    )

    min_top_angle: int = IntField(
        "Min Top Angle", category="Angles/Top", default=0, min=0, max=180
    )
    max_top_angle: int = IntField(
        "Max Top Angle", category="Angles/Top", default=180, min=0, max=180
    )

    # Invert
    invert_base_angle: bool = BoolField(
        "Invert Base Angle", category="Angles/Invertions", default=False
    )
    invert_top_angle: bool = BoolField(
        "Invert Top Angle", category="Angles/Invertions", default=False
    )


class MovingHeadRuntime(ObservableModel):
    current_animation: str = RuntimeField("", "Current Animation")
    current_transformer: str = RuntimeField("", "Current Transformer")
    fps: int = RuntimeField(0, "FPS")
    http_port: int = RuntimeField(0, "HTTP Port", "Firmware/Ports")
    udp_port: int = RuntimeField(0, "UDP Port", "Firmware/Ports")
    min_angle: int = RuntimeField(0, "Minimum Angle", "Firmware/Servo Limits")
    max_angle: int = RuntimeField(0, "Maximum Angle", "Firmware/Servo Limits")
    min_pulse_us: int = RuntimeField(0, "Minimum Pulse (µs)", "Firmware/Servo Limits")
    max_pulse_us: int = RuntimeField(0, "Maximum Pulse (µs)", "Firmware/Servo Limits")
    led_max_value: int = RuntimeField(0, "Maximum Value", "Firmware/LED Limits")
    top_servo_pin: int = RuntimeField(0, "Top Servo", "Firmware/Pins")
    base_servo_pin: int = RuntimeField(0, "Base Servo", "Firmware/Pins")
    led_r_pin: int = RuntimeField(0, "LED Red", "Firmware/Pins")
    led_g_pin: int = RuntimeField(0, "LED Green", "Firmware/Pins")
    led_b_pin: int = RuntimeField(0, "LED Blue", "Firmware/Pins")


class MovingHead(OutputDevice[MovingHeadSettings, MovingHeadRuntime]):
    BADGE_COLOR = "#af0101"
    DEVICE_TYPE_NAME = DeviceTypeName.MOVING_HEAD

    def __init__(self, config):
        super().__init__(config)
        self.logger = Logger(f"MovingHead{{{self.id}}}")

        self.socket = None
        self.packetIndex = 0

        self.manual: bool = False
        self.auto_tick = False

        self.controller = MovingHeadController(self)

        # Packet queue for async processing
        self._packet_queue = []
        self._packet_lock = threading.Lock()
        self._packet_thread = None
        self._packet_thread_running = False

    def test_connection(self) -> bool:
        try:
            result = requests.get(
                f"http://{self.config.ip}:{self.config.http_port}/config",
                timeout=5,
            )
            result.raise_for_status()
            data = result.json()
            ports, limits, pins = data["ports"], data["limits"], data["pins"]
            servo, led = limits["servo"], limits["led"]
            values = {
                "http_port": ports["http"],
                "udp_port": ports["udp"],
                "min_angle": servo["min_angle"],
                "max_angle": servo["max_angle"],
                "min_pulse_us": servo["min_pulse_us"],
                "max_pulse_us": servo["max_pulse_us"],
                "led_max_value": led["max_value"],
                "top_servo_pin": pins["top_servo"],
                "base_servo_pin": pins["base_servo"],
                "led_r_pin": pins["led_r"],
                "led_g_pin": pins["led_g"],
                "led_b_pin": pins["led_b"],
            }
            if any(type(value) is not int for value in values.values()):
                raise ValueError("Firmware configuration values must be integers")
            if not (
                1 <= values["http_port"] <= 65535 and 1 <= values["udp_port"] <= 65535
            ):
                raise ValueError("Invalid firmware port")
            if not (
                0 <= values["min_angle"] < values["max_angle"] <= 180
                and 0 < values["min_pulse_us"] < values["max_pulse_us"]
                and values["led_max_value"] > 0
                and all(
                    values[name] >= 0
                    for name in (
                        "top_servo_pin",
                        "base_servo_pin",
                        "led_r_pin",
                        "led_g_pin",
                        "led_b_pin",
                    )
                )
            ):
                raise ValueError("Invalid firmware limits or pins")
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            self.logger.warning(f"Could not read firmware configuration: {e}")
            return False
        for name, value in values.items():
            setattr(self.runtime, name, value)
        return True

    def connect_socket(self):
        """Fetch the firmware configuration and open a UDP socket."""
        try:
            if self.test_connection():
                self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.socket.settimeout(1)
                self.addr = (self.config.ip, self.runtime.udp_port)
                self.controller.rebuild_animations()
                self.packetIndex = 0
                self.logger.info(f"Successfully tested connection to {self.config.ip}")
            else:
                raise ConnectionError("Device did not answer /config, ip problem?")
        except OSError as e:
            self.logger.error(f"Error connecting to {self.config.ip}: {e}")
            notifications.error.emit(
                "Connection Error",
                f"Failed to connect to {self.config.ip}. Please check the IP address and ensure the device is powered on. Error details: {traceback.format_exc()}",
            )
            self.socket = None

    def disconnect(self):
        self._packet_thread_running = False
        if self._packet_thread:
            self._packet_thread.join(timeout=1)
        if self.socket:
            self.socket.close()
            self.socket = None
        return super().disconnect()

    def scan_for_device(self):
        return self.test_connection()

    def init_device(self):
        """Initialize the device state (e.g. LED and base servo)."""
        self.connect_socket()
        if not self.socket:
            return False
        self.sendCommand(RGB(255, 255, 255))
        # Start packet processing thread
        self._start_packet_thread()
        return True

    def _start_packet_thread(self):
        """Start the background thread for processing device packets."""
        if not self._packet_thread_running:
            self._packet_thread_running = True
            self._packet_thread = threading.Thread(
                target=self._process_packets, daemon=True
            )
            self._packet_thread.start()

    def _process_packets(self):
        """Background thread that processes queued packets."""
        while self._packet_thread_running:
            with self._packet_lock:
                if self._packet_queue:
                    packet = self._packet_queue.pop(0)
                else:
                    packet = None

            if packet:
                self.controller.handlePacket(packet)
            else:
                threading.Event().wait(0.001)  # Sleep briefly if no packets

    def send_message(self, message: str):
        """Send a text packet over the UDP connection.

        If the connection is lost, this function will attempt to reconnect.
        """
        if not self.socket:
            try:
                self.connect_socket()
            except ConnectionError:
                return
        try:
            if self.socket:
                self.packetIndex = (self.packetIndex + 1) & 0xFFFFFFFF
                self.socket.sendto(
                    (f"{self.packetIndex};{message}").encode(), self.addr
                )

        except OSError as e:
            self.logger.error(f"Error sending message : {e}")
            notifications.error.emit(
                "Connection Error",
                f"Failed to send message to {self.config.ip}. Error details: {traceback.format_exc()}",
            )

    def on_config_changed(self, field: str):
        self.controller.rebuild_animations()

    # TODO: Rename this to lower case
    def sendCommand(self, command: Command):
        # print(command.toMHCommand())
        self.send_message(command.serialize_udp())

    def sendCommands(self, commands: list[Command]):
        commands_dicts = [command.serialize_udp() for command in commands]
        self.send_message(";".join(commands_dicts))

    def on(self, packet: PacketData):
        if not self.socket:
            return

        if packet.packet_type == PacketType.MANUAL_MODE:
            self.manual = packet.packet_status == PacketStatus.ON
            return
        elif packet.packet_type == PacketType.AUTO_TICK:
            self.auto_tick = packet.packet_status == PacketStatus.ON
            return

        # Queue the packet for async processing instead of blocking
        with self._packet_lock:
            self._packet_queue.append(packet)

        return super().on(packet)
