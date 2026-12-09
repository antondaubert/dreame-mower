import base64
import logging
import json
import random
import socket
import ssl
import time
from threading import Lock, Timer
from paho.mqtt import client as mqtt_client
from typing import Any, Optional, Callable, Dict

from .cloud_base import DreameMowerCloudBase


def mqtt_broker_host(host_name: str) -> str:
    """The broker to connect to for the host the cloud names for a device.

    That host, e.g. ``10000.mt.us.iot.dreame.tech``, may lead to a broker
    that accepts the connection and the subscription but forwards no pushes.
    The region's ``app.`` broker of the same domain carries them; where both
    names lead to the same broker, nothing changes. A name without that
    shape, or an ``app.`` name that does not exist, keeps the host as named.
    A lookup that fails for another reason, such as a resolver not answering
    yet, keeps the ``app.`` name: the client keeps its broker across
    reconnects, so falling back then would hold it to the silent one.
    Blocking: resolves the name.
    """
    labels = host_name.split(".")
    if len(labels) < 4 or labels[1] != "mt" or labels[0] == "app":
        return host_name
    app_host = ".".join(["app", *labels[1:]])
    try:
        socket.getaddrinfo(app_host, None)
    except socket.gaierror as ex:
        if ex.errno in _NO_SUCH_NAME:
            return host_name
    except OSError:
        pass
    if app_host != host_name:
        _LOGGER.info("Connecting to the MQTT broker %s for %s", app_host, host_name)
    return app_host


# Lookup errors that say the name does not exist, as opposed to failing to
# answer. EAI_NODATA is not defined on every platform.
_NO_SUCH_NAME = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}

_LOGGER = logging.getLogger(__name__)

# The kind of history a history request asks for: the records of an event.
_HISTORY_TYPE_EVENT = 3

# Where the cloud fetches a file from the device, and the code it answers with
# when the device took too long to send it.
_DEVICE_FILE_PATH = "file-bridge/user/getDeiviceFile"
_DEVICE_FILE_TIMEOUT_CODE = 10500
_JPEG_START = b"\xff\xd8"

# Constants
RECONNECT_DELAY_SECONDS = 10
MQTT_KEEPALIVE_SECONDS = 50

# A broker can keep the connection and the subscription alive while it no
# longer forwards any push, and only a new session brings them back. After
# this long without a push the session is renewed; while the silence lasts,
# each further renewal waits for the next step, the last one repeating.
# Devices can be silent for long on their own (a pool robot under water), so
# the steps keep that cheap.
MQTT_SILENCE_RENEW_SECONDS = (10 * 60, 20 * 60, 30 * 60)
MQTT_SILENCE_CHECK_SECONDS = 60


class DreameMowerCloudDevice:
    # Instance attributes type hints (for mypy)
    _mqtt_message_callback: Optional[Callable[[Dict[str, Any]], None]]
    _mqtt_connected_callback: Optional[Callable[[], None]]
    _mqtt_disconnected_callback: Optional[Callable[[], None]]
    def __init__(
        self,
        username: str,
        password: str,
        country: str,
        account_type: str,
        device_id: str,
    ) -> None:
        # Initialize cloud base functionality via composition
        self._cloud_base = DreameMowerCloudBase(username, password, country, account_type)
        
        # Device-specific fields
        self._device_id = device_id
        self._mqtt_reconnect_timer: Optional[Timer] = None
        self._host: Optional[str] = None
        self._model: Optional[str] = None
        self._uid: Optional[str] = None
        
        # MQTT-specific fields
        self._mqtt_client_connected = False
        self._mqtt_client_connecting = False
        self._mqtt_client: Optional[mqtt_client.Client] = None
        self._mqtt_message_callback = None
        self._mqtt_connected_callback = None
        self._mqtt_disconnected_callback = None
        # The topic the pushes are subscribed on, for the log.
        self._mqtt_topic: Optional[str] = None
        # The broker connected to, which may differ from the host the cloud names.
        self._mqtt_broker: Optional[str] = None
        # Stream key not required for MQTT; removed to simplify state
        self._mqtt_client_key: Optional[str] = None        
        # Track if device is reachable via cloud API
        self._device_reachable = True
        # Keeps commands from overlapping, see send().
        self._send_lock = Lock()
        # The broker connected to, split for building a new client.
        self._mqtt_host_name: Optional[str] = None
        self._mqtt_port: Optional[int] = None
        # When the last push arrived (or the session started), monotonic, and
        # how often the session was renewed since; see _check_mqtt_silence().
        self._mqtt_last_push = time.monotonic()
        self._mqtt_silence_renewals = 0
        self._mqtt_silence_timer: Optional[Timer] = None
        # Set while a session is wanted: from connect() until disconnect().
        self._mqtt_watchdog_armed = False
        # Keeps a session renewal and disconnect() from crossing.
        self._mqtt_client_lock = Lock()
    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def connected(self) -> bool:
        return self._cloud_base.connected and self._mqtt_client_connected

    @property
    def device_reachable(self) -> bool:
        """Return True if the device is reachable via cloud API."""
        return self._device_reachable

    def disconnect(self):
        """Disconnect both MQTT and cloud base."""
        # Cleanup MQTT-specific resources first
        with self._mqtt_client_lock:
            self._mqtt_watchdog_armed = False
            self._mqtt_silence_timer_cancel()
            if self._mqtt_client is not None:
                self._mqtt_client.loop_stop()
                self._mqtt_client.disconnect()
                self._mqtt_client = None
                self._mqtt_client_connected = False
                self._mqtt_client_connecting = False
        self._mqtt_message_callback = None
        self._mqtt_connected_callback = None
        self._mqtt_disconnected_callback = None
        
        # Delegate to cloud base for auth cleanup
        self._cloud_base.disconnect()

    def _mqtt_reconnect_timer_cancel(self):
        if self._mqtt_reconnect_timer is not None:
            self._mqtt_reconnect_timer.cancel()
            del self._mqtt_reconnect_timer
            self._mqtt_reconnect_timer = None

    def _mqtt_reconnect_timer_task(self, client: Optional[mqtt_client.Client] = None):
        """Timer task to attempt MQTT reconnection if still disconnected.

        Previously this only flipped a flag and logged; now it will actively
        attempt a reconnect if the client object exists and we are still in a
        connecting state. A timer set for a client that has since been
        replaced does nothing.
        """
        self._mqtt_reconnect_timer_cancel()
        current = self._mqtt_client
        if not current:
            return
        if client is not None and client is not current:
            return
        if self._mqtt_client_connected:
            return  # Already connected
        if not self._mqtt_client_connecting:
            # Nothing is trying to connect; attempt now
            self._mqtt_client_connecting = True
        try:
            _LOGGER.debug("MQTT reconnect timer firing; attempting reconnect...")
            current.reconnect()
        except Exception as ex:
            _LOGGER.warning("MQTT reconnect attempt failed: %s", ex, exc_info=True)
            # Schedule another attempt
            self._mqtt_reconnect_timer = Timer(
                RECONNECT_DELAY_SECONDS, self._mqtt_reconnect_timer_task, args=(current,)
            )
            self._mqtt_reconnect_timer.start()

    def _mqtt_silence_timer_cancel(self) -> None:
        if self._mqtt_silence_timer is not None:
            self._mqtt_silence_timer.cancel()
            self._mqtt_silence_timer = None

    def _mqtt_silence_timer_start(self) -> None:
        self._mqtt_silence_timer_cancel()
        timer = Timer(MQTT_SILENCE_CHECK_SECONDS, self._mqtt_silence_timer_task)
        timer.daemon = True
        self._mqtt_silence_timer = timer
        timer.start()

    def _mqtt_silence_timer_task(self) -> None:
        try:
            self._check_mqtt_silence(time.monotonic())
        except Exception as ex:
            _LOGGER.warning("MQTT silence check failed: %s", ex, exc_info=True)
        with self._mqtt_client_lock:
            if self._mqtt_watchdog_armed:
                self._mqtt_silence_timer_start()

    def _check_mqtt_silence(self, now: float) -> None:
        """Renew the MQTT session once it has been silent for too long."""
        if self._mqtt_client is None:
            # A renewal that failed left no client: try again.
            if self._mqtt_watchdog_armed:
                self._renew_mqtt_session()
            return
        if not self._mqtt_client_connected:
            # Not connected: the reconnect handling is in charge.
            return
        step = min(self._mqtt_silence_renewals, len(MQTT_SILENCE_RENEW_SECONDS) - 1)
        silence = now - self._mqtt_last_push
        if silence < MQTT_SILENCE_RENEW_SECONDS[step]:
            return
        # Only the first renewal of a silent stretch is worth an info line: a
        # device that stays silent on its own would repeat it all day.
        _LOGGER.log(
            logging.INFO if self._mqtt_silence_renewals == 0 else logging.DEBUG,
            "No push from the MQTT broker %s for %d min; renewing the session",
            self._mqtt_broker, silence // 60,
        )
        self._mqtt_silence_renewals += 1
        self._mqtt_last_push = now
        self._renew_mqtt_session()

    def _renew_mqtt_session(self) -> None:
        """Replace the MQTT client with a new one: a new session and subscription.

        The old client is detached first, so its going away does not count as
        a disconnect of the device.
        """
        with self._mqtt_client_lock:
            if not self._mqtt_watchdog_armed or self._mqtt_host_name is None or self._mqtt_port is None:
                return
            old_client = self._mqtt_client
            self._mqtt_client = None
            self._mqtt_client_connected = False
            self._mqtt_client_connecting = False
            self._mqtt_reconnect_timer_cancel()
            if old_client is not None:
                old_client.on_connect = None
                old_client.on_disconnect = None
                old_client.on_message = None
                old_client.on_subscribe = None
                old_client.loop_stop()
                old_client.disconnect()
            # The broker takes the cloud key as the password; a stale one
            # would end the new session at once.
            if self._cloud_base._key_expire and time.time() > self._cloud_base._key_expire:
                self._cloud_base.connect()
            client = self._create_mqtt_client(self._mqtt_host_name)
            # Connecting in the client's loop keeps retrying until the
            # broker takes the connection.
            client.connect_async(self._mqtt_host_name, self._mqtt_port, MQTT_KEEPALIVE_SECONDS)
            self._mqtt_client_connecting = True
            self._mqtt_client = client
            client.loop_start()

    def _create_mqtt_client(self, host_name: str) -> mqtt_client.Client:
        """Create an MQTT client with its callbacks and credentials, not yet connected."""
        client = mqtt_client.Client(
            mqtt_client.CallbackAPIVersion.VERSION1,  # type: ignore[attr-defined]
            f"{self._cloud_base._api_strings[53]}{self._uid}{self._cloud_base._api_strings[54]}{DreameMowerCloudDevice.get_random_agent_id()}{self._cloud_base._api_strings[54]}{host_name}",
            clean_session=True,
            userdata=self,
        )
        client.on_connect = DreameMowerCloudDevice._on_mqtt_client_connect
        client.on_disconnect = DreameMowerCloudDevice._on_mqtt_client_disconnect
        client.on_message = DreameMowerCloudDevice._on_mqtt_client_message
        client.on_subscribe = DreameMowerCloudDevice._on_mqtt_client_subscribe
        client.reconnect_delay_set(1, 15)
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
        self._mqtt_client_key = self._cloud_base._key
        client.username_pw_set(self._cloud_base._uuid, self._mqtt_client_key)
        return client

    def _refresh_mqtt_credentials(self) -> bool:
        """Update MQTT client authentication if new credentials are available.
        
        Returns True if credentials were updated (indicating auth-related connection
        issues should be retried), False if no change (indicating network issues).
        """
        if self._mqtt_client_key != self._cloud_base._key and self._mqtt_client is not None:
            self._mqtt_client_key = self._cloud_base._key
            self._mqtt_client.username_pw_set(self._cloud_base._uuid, self._mqtt_client_key)
            return True
        return False

    @staticmethod
    def _on_mqtt_client_connect(client, self, flags, rc):
        self._mqtt_client_connecting = False
        self._mqtt_reconnect_timer_cancel()
        if rc == 0:
            if not self._mqtt_client_connected:
                self._mqtt_client_connected = True
            # The silence counts from here: time spent disconnected is the
            # reconnect handling's business.
            self._mqtt_last_push = time.monotonic()
            self._mqtt_topic = (
                f"/{self._cloud_base._api_strings[7]}/{self._device_id}/{self._uid}/{self._model}/{self._cloud_base._country}/"
            )
            _LOGGER.debug("MQTT connected to %s, subscribing to %s", self._mqtt_broker, self._mqtt_topic)
            client.subscribe(self._mqtt_topic)
            if self._mqtt_connected_callback:
                try:
                    self._mqtt_connected_callback()
                except Exception as ex:
                    _LOGGER.error("Error in MQTT connected callback: %s", ex, exc_info=True)
        else:
            _LOGGER.warning("MQTT client connection failed: %s", rc)
            if not self._refresh_mqtt_credentials():
                self._mqtt_client_connected = False

    @staticmethod
    def _on_mqtt_client_disconnect(client, self, rc):
        # Mark disconnected state
        was_connected = self._mqtt_client_connected
        self._mqtt_client_connected = False

        # Call disconnected callback if we were previously connected
        if was_connected and self._mqtt_disconnected_callback:
            try:
                self._mqtt_disconnected_callback()
            except Exception as ex:
                _LOGGER.error("Error in MQTT disconnected callback: %s", ex, exc_info=True)

        if rc == 0:
            return

        # Logged at debug: a quick reconnect is routine, and a lasting drop is
        # reported by the device once its grace period runs out.
        _LOGGER.debug("Unexpected MQTT disconnect rc=%s", rc)

        # Attempt to refresh credentials if auth related
        if not self._refresh_mqtt_credentials():
            if rc == 5 and self._cloud_base._key_expire:
                # Key expired, re-login
                self._cloud_base.connect()
                self._refresh_mqtt_credentials()

        if not self._mqtt_client:
            return

        if not self._mqtt_client_connecting:
            self._mqtt_client_connecting = True
            try:
                _LOGGER.info("Attempting immediate MQTT reconnect...")
                client.reconnect()
            except Exception as ex:
                _LOGGER.warning("Immediate reconnect failed: %s", ex, exc_info=True)

        # Always (re)schedule timer if we are not connected
        if not self._mqtt_client_connected:
            self._mqtt_reconnect_timer_cancel()
            self._mqtt_reconnect_timer = Timer(
                RECONNECT_DELAY_SECONDS, self._mqtt_reconnect_timer_task, args=(client,)
            )
            self._mqtt_reconnect_timer.start()

    @staticmethod
    def _on_mqtt_client_subscribe(client, self, mid, granted_qos):
        # The broker answers 128 for a subscription it refuses: then no push
        # will ever arrive on that topic.
        if any(qos >= 128 for qos in granted_qos):
            _LOGGER.warning("The broker refused the subscription to %s: no live updates will arrive", self._mqtt_topic)
        else:
            _LOGGER.debug("Subscribed to %s (QoS %s)", self._mqtt_topic, list(granted_qos))

    @staticmethod
    def _on_mqtt_client_message(client, self, message):
        # Receiving a message means the device is reachable
        self._device_reachable = True
        self._mqtt_last_push = time.monotonic()
        self._mqtt_silence_renewals = 0

        if self._mqtt_message_callback:
            try:
                payload = message.payload.decode("utf-8")
                _LOGGER.debug("Push on %s: %.500s", message.topic, payload)
                response = json.loads(payload)
                if "data" in response and response["data"]:
                    self._mqtt_message_callback(response["data"])
            except json.JSONDecodeError as ex:
                _LOGGER.error("MQTT message JSON decode error: %s payload=%r", ex, message.payload, exc_info=True)
            except Exception as ex:
                _LOGGER.error("Unhandled error processing MQTT message: %s", ex, exc_info=True)

    @staticmethod
    def get_random_agent_id() -> str:
        letters = "ABCDEF"
        result_str = "".join(random.choice(letters) for i in range(13))
        return result_str

    def connect(
        self,
        message_callback: Callable[[Dict[str, Any]], None],
        connected_callback: Callable[[], None],
        disconnected_callback: Callable[[], None],
    ) -> bool:
        """Connect to cloud and establish MQTT for real-time updates.

        Requirements:
        - message_callback, connected_callback, and disconnected_callback must all
            be provided; otherwise a ValueError will be raised.

        Behavior:
        - Ensures cloud session is established
        - Initializes device info necessary for MQTT
        - Creates and connects the MQTT client, registers callbacks
        - Returns True on success, False on failure
        """
        # Enforce required callbacks for MQTT usage
        if message_callback is None or connected_callback is None or disconnected_callback is None:
            raise ValueError("connect requires message_callback, connected_callback, and disconnected_callback")

        # If we're already fully connected (cloud + MQTT), just update callbacks and return
        if self.connected:
            self._mqtt_message_callback = message_callback
            self._mqtt_connected_callback = connected_callback
            self._mqtt_disconnected_callback = disconnected_callback
            return True

        if not self._initialize_mqtt_connection_state():
            return False

        # Register callbacks and ensure MQTT is created
        self._mqtt_message_callback = message_callback
        self._mqtt_connected_callback = connected_callback
        self._mqtt_disconnected_callback = disconnected_callback

        if self._mqtt_client:
            # MQTT client exists; refresh credentials and ensure a (re)connect attempt if needed
            self._refresh_mqtt_credentials()
            if not self._mqtt_client_connected and not self._mqtt_client_connecting:
                try:
                    self._mqtt_client_connecting = True
                    self._mqtt_client.reconnect()
                except Exception as ex:
                    _LOGGER.warning("connect: immediate MQTT reconnect failed: %s", ex, exc_info=True)
                    # Schedule a delayed retry
                    self._mqtt_reconnect_timer_cancel()
                    self._mqtt_reconnect_timer = Timer(
                        RECONNECT_DELAY_SECONDS, self._mqtt_reconnect_timer_task, args=(self._mqtt_client,)
                    )
                    self._mqtt_reconnect_timer.start()
            return True
        
        try:
            assert self._host is not None, "Host must be set after initialization"
            host_str = self._host.strip()
            parts = host_str.split(":") if host_str else []
            host_name = parts[0] if parts else ""
            if not host_name:
                _LOGGER.error("connect: Invalid host '%s' (empty host name)", host_str)
                return False
            if len(parts) < 2:
                _LOGGER.error("connect: Missing port in host '%s'", host_str)
                return False
            try:
                port = int(parts[1])
            except ValueError:
                _LOGGER.error("connect: Non-integer port in host '%s'", host_str)
                return False
            host_name = mqtt_broker_host(host_name)
            self._mqtt_broker = f"{host_name}:{port}"
            self._mqtt_host_name = host_name
            self._mqtt_port = port
            client = self._create_mqtt_client(host_name)
            self._mqtt_client = client
            client.connect(host_name, port, MQTT_KEEPALIVE_SECONDS)
            client.loop_start()
            with self._mqtt_client_lock:
                self._mqtt_last_push = time.monotonic()
                self._mqtt_silence_renewals = 0
                self._mqtt_watchdog_armed = True
                self._mqtt_silence_timer_start()
            return True
        except Exception as e:
            _LOGGER.error("MQTT client connection failed. error: %s", e)
            return False

    def _initialize_mqtt_connection_state(self) -> bool:
        """Initialize minimal internal state required for MQTT.

        What we truly need for an MQTT connection is the device's model, uid,
        and MQTT host. All of these are available from the core device info
        endpoint. We don't need additional OTC parameters to establish the
        connection, so this keeps the flow lean.

        Returns:
            True if base device info was fetched and applied; False otherwise.
        """
        if not self._cloud_base.connected:
            if not self._cloud_base.connect():
                _LOGGER.warning("_initialize_mqtt_connection_state: Unable to connect. Connection failed.")
                return False

        # Fetch base device info and populate internal fields used by MQTT
        response = self._cloud_base._api_call(
            f"{self._cloud_base._api_strings[23]}/{self._cloud_base._api_strings[24]}/{self._cloud_base._api_strings[27]}/{self._cloud_base._api_strings[29]}",
            {"did": self._device_id},
        )
        if not response or response.get("code") != 0 or "data" not in response:
            _LOGGER.warning(
                "_initialize_mqtt_connection_state: Failed to fetch base device info for did=%s", self._device_id
            )
            return False

        data = response["data"]
        if not data:
            _LOGGER.warning(
                "_initialize_mqtt_connection_state: Base device info is empty for did=%s", self._device_id
            )
            return False
        try:
            self._uid = data[self._cloud_base._api_strings[8]]
            self._device_id = str(data["did"])  # Coerce to str for consistency
            self._model = data[self._cloud_base._api_strings[35]]
            self._host = data[self._cloud_base._api_strings[9]]
        except KeyError as ex:
            _LOGGER.warning(
                "_initialize_mqtt_connection_state: Base device info missing required key: %s", ex, exc_info=True
            )
            return False
        return True

    def get_device_info(self) -> Optional[dict]:
        """Get device information without touching internal state.
        
        Returns:
            Device info dict if successful, None if failed
        """
        if not self._cloud_base.connected:
            _LOGGER.info("get_device_info: Not connected. Attempting to connect.")
            self._cloud_base.connect()
            
        if not self._cloud_base.connected:
            _LOGGER.warning("get_device_info: Unable to connect. Connection failed.")
            return None
        
        devices = self._cloud_base.get_devices()
        if devices is not None:
            found = list(
                filter(
                    lambda d: str(d["did"]) == self._device_id,
                    devices[self._cloud_base._api_strings[34]][self._cloud_base._api_strings[36]],
                )
            )
            if len(found) > 1:
                _LOGGER.warning("get_device_info: Found %d devices with ID %s, using first one", len(found), self._device_id)
            if len(found) > 0:
                return found[0]
        
        _LOGGER.warning("get_device_info: Device with ID %s not found in devices list", self._device_id)
        return None

    def send(self, method: str, parameters: Any, retry_count: int = 2, quiet_offline: bool = False) -> Any:
        """Send one command to the device and return what it answered.

        The cloud pairs a command with the device's answer by the request ID the
        command carries, so only one command may be in flight at a time: two that
        overlap take the same ID and are then answered with each other's reply.
        With quiet_offline, an offline device is logged at debug only, for
        callers that expect it to be offline at times.
        """
        with self._send_lock:
            return self._send(method, parameters, retry_count, quiet_offline)

    def _send(self, method: str, parameters: Any, retry_count: int = 2, quiet_offline: bool = False) -> Any:
        host = ""
        if self._host and len(self._host):
            host = f"-{self._host.split('.')[0]}"

        api_response = self._cloud_base._api_call(
            f"{self._cloud_base._api_strings[37]}{host}/{self._cloud_base._api_strings[27]}/{self._cloud_base._api_strings[38]}",
            {
                "did": self._device_id,
                "id": self._cloud_base._id,
                "data": {
                    "did": self._device_id,
                    "id": self._cloud_base._id,
                    "method": method,
                    "params": parameters,
                },
            },
            retry_count,
        )
        self._cloud_base._id = self._cloud_base._id + 1

        # Handle device offline/timeout specifically
        if api_response and api_response.get("code") == 80001:
            self._device_reachable = False
            _LOGGER.log(
                logging.DEBUG if quiet_offline else logging.WARNING,
                "DreameMowerCloudDevice.send device offline (80001): %s", api_response)
            raise TimeoutError(
                f"Device offline: {api_response.get('msg', 'Device may be offline and command sending timed out')}")
        
        # Handle other error codes
        if api_response and api_response.get("code", 0) != 0:
            code = api_response.get("code")
            msg = api_response.get("msg", f"Unknown error code: {code}")
            _LOGGER.warning(
                "DreameMowerCloudDevice.send failed with code %s: %s", code, msg)
            raise RuntimeError(f"Cloud API error {code}: {msg}")
        
        # Handle malformed or empty responses
        if api_response is None:
            _LOGGER.warning("DreameMowerCloudDevice.send received None response")
            raise ConnectionError("No response from cloud API")
        
        # Successful response - device is reachable
        self._device_reachable = True
        
        if "data" not in api_response:
            _LOGGER.debug("DreameMowerCloudDevice.send response has no 'data' field: %s", api_response)
            return None  # Explicitly return None for successful but empty responses
        
        if "result" not in api_response["data"]:
            _LOGGER.debug("DreameMowerCloudDevice.send response has no 'result' in data: %s", api_response)
            return None  # Explicitly return None for successful but empty results
        
        return api_response["data"]["result"]

    def get_batch_device_datas(self, props) -> Any:
        if not self._cloud_base.connected:
            _LOGGER.info("get_batch_device_datas: Not connected. Attempting to connect.")
            self._cloud_base.connect()
            
        if not self._cloud_base.connected:
            raise ConnectionError("get_batch_device_datas: Unable to connect. Connection failed.")
                
        api_response = self._cloud_base._api_call(
            f"{self._cloud_base._api_strings[23]}/{self._cloud_base._api_strings[26]}/{self._cloud_base._api_strings[44]}",
            {"did": self._device_id, self._cloud_base._api_strings[35]: props},
        )
        if api_response is None or "data" not in api_response:
            return None
        return api_response["data"]

    def check_device_version(self) -> Any:
        """Query the cloud OTA service for firmware update availability.

        POSTs to iotuserbind/checkDeviceVersion and returns the ``data`` object,
        which reports the installed version (``curVersion``), whether a newer
        firmware exists (``hasNewFirmware``), the available ``newVersion`` and
        its release notes (``description``). The service compares against the
        latest published firmware for the model; the device's own 1:2 property
        only flips once an OTA has actually been assigned to the device.
        """
        if not self._cloud_base.connected:
            _LOGGER.info("check_device_version: Not connected. Attempting to connect.")
            self._cloud_base.connect()

        if not self._cloud_base.connected:
            raise ConnectionError("check_device_version: Unable to connect. Connection failed.")

        api_response = self._cloud_base._api_call(
            f"{self._cloud_base._api_strings[23]}/{self._cloud_base._api_strings[24]}/checkDeviceVersion",
            {"did": self._device_id},
        )
        if api_response is None or "data" not in api_response:
            return None
        return api_response["data"]

    def manual_firmware_update(self) -> Any:
        """Ask the cloud OTA service to push the latest firmware to the device.

        POSTs to iotuserbind/manualFirmwareUpdate and returns the whole response,
        whose ``code`` is 0 when the service accepted the request. The device then
        downloads and installs the firmware on its own, reporting its progress on
        the 1:2 and 1:3 properties.
        """
        if not self._cloud_base.connected:
            _LOGGER.info("manual_firmware_update: Not connected. Attempting to connect.")
            self._cloud_base.connect()

        if not self._cloud_base.connected:
            raise ConnectionError("manual_firmware_update: Unable to connect. Connection failed.")

        # Never retried: a repeated request must not start a second update.
        return self._cloud_base._api_call(
            f"{self._cloud_base._api_strings[23]}/{self._cloud_base._api_strings[24]}/manualFirmwareUpdate",
            {"did": self._device_id},
            retry_count=0,
        )

    def get_properties(self, parameters: Any = None, retry_count: int = 1, quiet_offline: bool = False) -> Any:
        return self.send("get_properties", parameters=parameters, retry_count=retry_count, quiet_offline=quiet_offline)

    def action(self, siid: int, aiid: int, parameters=[], retry_count: int = 2) -> Any:
        if parameters is None:
            parameters = []

        return self.send("action", parameters={
            "did": str(self.device_id),
            "siid": siid,
            "aiid": aiid,
            "in": parameters,
        }, retry_count=retry_count)

    def get_event_history(self, siid: int, eiid: int, since: int, limit: int) -> Optional[list]:
        """Return the cloud's records of an event since a unix time, newest first.

        Each record carries the event's arguments as a JSON string under
        "history". Returns None when the cloud does not answer.
        """
        api = self._cloud_base._api_strings
        response = self._cloud_base._api_call(
            f"{api[23]}/{api[25]}/{api[43]}",
            {
                "did": self._device_id,
                "siid": siid,
                "eiid": eiid,
                api[42]: _HISTORY_TYPE_EVENT,
                "from": since,
                "limit": limit,
            },
        )
        if not response or response.get("code") != 0:
            _LOGGER.debug("Event history of %s:%s not available: %s", siid, eiid, response)
            return None
        data = response.get("data") or {}
        records = data.get("list")
        return records if isinstance(records, list) else []

    def get_device_file(self, filename: str, kind: str, timeout: float = 30) -> tuple[Optional[bytes], bool]:
        """Fetch a file the device keeps, through the cloud, which asks the device for it.

        Returns the file and whether a later try may still get it: the cloud
        gives up on a device that takes too long to send the file, which a slow
        connection to the device does, while a file the device does not have
        fails at once.
        """
        status, answer = self._cloud_base.post_json(
            _DEVICE_FILE_PATH,
            {"did": str(self._device_id), "fileinfo": json.dumps({"filename": filename, "type": kind})},
            timeout,
        )
        if status is None:
            return None, True
        if isinstance(answer, bytes):
            if status == 200 and answer.startswith(_JPEG_START):
                return answer, False
            _LOGGER.debug("Device file %s answered %s with %s", filename, status, answer[:80])
            return None, True
        data = answer.get("data") if isinstance(answer, dict) else None
        content = data.get("byte") if isinstance(data, dict) else None
        if status == 200 and isinstance(content, str) and content:
            try:
                decoded = base64.b64decode(content)
            except ValueError:
                return None, False
            return (decoded, False) if decoded.startswith(_JPEG_START) else (None, True)
        code = answer.get("code") if isinstance(answer, dict) else None
        _LOGGER.debug("Device file %s not received (%s): %s", filename, status, answer)
        return None, code == _DEVICE_FILE_TIMEOUT_CODE

    def get_file_download_url(self, filename: str) -> Optional[str]:
        """Return a signed download URL for the given device file path.

        Happy-path only: raises if the underlying API call fails (because
        _api_call with raise_on_error=True will propagate) and returns None
        only when the response shape is not as expected or no URL is present.

        Args:
            filename: Full hierarchical path (include ali_dreame/ prefix).

        Returns:
            The signed HTTPS URL string, or None if not available.
        """
        api = self._cloud_base._api_strings
        url = f"{api[23]}/{api[39]}/{api[55]}"
        params = {
            "did": self._device_id,
            api[35]: self._model,
            api[40]: filename,
            api[21]: self._cloud_base._country,
        }
        resp = self._cloud_base._api_call(url, params, raise_on_error=True)
        if resp["code"] != 0:
            return None
        data = resp["data"]
        if isinstance(data, str) and data.startswith("http"):
            return data
        return None



