"""esp32tl: test unmodified ESP32 firmware through its wires.

This module is the package's public API: every class, exception and constant a test names, which
`__all__` lists. A test imports them from here, `from esp32tl import Boot, Message`, not from the
module that defines them, which may move. `esp32tl.units` (durations, speeds, distances, rates,
positions and their constructors) and `esp32tl.recording` (the recording format) are public
modules too; every other module is internal.

`import esp32tl` alone imports no other module of the package: the first use of a name imports it
from its module, the first use of `esp32tl.units` or `esp32tl.recording` imports that module, and
the first use of `esp32tl.__version__` reads the installed package's metadata (PEP 562). Every
process that imports any module of the package runs this file first, the log forwarder's among them
(`esp32tl.backends.log_forwarder`), which needs none of it. To export a name, add it to the imports
below, which type checkers read, to `_SOURCES` and to `__all__`; tests/test_public_api.py compares
the three."""

import typing as _typing
from importlib import import_module as _import_module

if _typing.TYPE_CHECKING:
    __version__: str

    from esp32tl import recording as recording
    from esp32tl import units as units
    from esp32tl.backends.esp32sim import BackendError as BackendError
    from esp32tl.bluetooth.air import Air as Air
    from esp32tl.bluetooth.air import AirError as AirError
    from esp32tl.bluetooth.controller import Pairing as Pairing
    from esp32tl.bluetooth.controller import UnderWay as UnderWay
    from esp32tl.bluetooth.controller import UnknownCommand as UnknownCommand
    from esp32tl.bluetooth.guest import GuestController as GuestController
    from esp32tl.bluetooth.le import Advertisement as Advertisement
    from esp32tl.bluetooth.le import BleCentral as BleCentral
    from esp32tl.bluetooth.le import BleDevice as BleDevice
    from esp32tl.bluetooth.le import BleError as BleError
    from esp32tl.bluetooth.le import BlePeripheral as BlePeripheral
    from esp32tl.bluetooth.le import Disconnection as Disconnection
    from esp32tl.bluetooth.le import DiscoveredCharacteristic as DiscoveredCharacteristic
    from esp32tl.bluetooth.le import DiscoveredService as DiscoveredService
    from esp32tl.bluetooth.le import Discovery as Discovery
    from esp32tl.bluetooth.le import GattCharacteristic as GattCharacteristic
    from esp32tl.bluetooth.le import GattRead as GattRead
    from esp32tl.bluetooth.le import GattService as GattService
    from esp32tl.bluetooth.le import GattWrite as GattWrite
    from esp32tl.bluetooth.le import LeConnection as LeConnection
    from esp32tl.bluetooth.le import LeEvent as LeEvent
    from esp32tl.bluetooth.le import LePairing as LePairing
    from esp32tl.bluetooth.le import Notification as Notification
    from esp32tl.bluetooth.le import Subscription as Subscription
    from esp32tl.bluetooth.peer import BluetoothDevice as BluetoothDevice
    from esp32tl.bluetooth.peer import ChannelEvent as ChannelEvent
    from esp32tl.bluetooth.peer import PeerError as PeerError
    from esp32tl.bluetooth.peer import Refusal as Refusal
    from esp32tl.bluetooth.peer import SppPeer as SppPeer
    from esp32tl.bluetooth.peer import WrittenLine as WrittenLine
    from esp32tl.boards import BoardProfile as BoardProfile
    from esp32tl.boards import I2cRoute as I2cRoute
    from esp32tl.boards import LineRoute as LineRoute
    from esp32tl.boards import ProfileError as ProfileError
    from esp32tl.boards import SdCardRoute as SdCardRoute
    from esp32tl.boards import UartRoute as UartRoute
    from esp32tl.build import Build as Build
    from esp32tl.build import FlashFile as FlashFile
    from esp32tl.flash import FlashSnapshot as FlashSnapshot
    from esp32tl.flash import Namespaces as Namespaces
    from esp32tl.flash import OtaData as OtaData
    from esp32tl.flash import OtaEntry as OtaEntry
    from esp32tl.flash import Partition as Partition
    from esp32tl.flash import Typed as Typed
    from esp32tl.flash import i8 as i8
    from esp32tl.flash import i16 as i16
    from esp32tl.flash import i32 as i32
    from esp32tl.flash import i64 as i64
    from esp32tl.flash import u8 as u8
    from esp32tl.flash import u16 as u16
    from esp32tl.flash import u32 as u32
    from esp32tl.flash import u64 as u64
    from esp32tl.interfaces import BoardOff as BoardOff
    from esp32tl.interfaces import NeverHappened as NeverHappened
    from esp32tl.interfaces import RunEnded as RunEnded
    from esp32tl.interfaces import SourceError as SourceError
    from esp32tl.interfaces.bluetooth import Bluetooth as Bluetooth
    from esp32tl.interfaces.bluetooth import BluetoothError as BluetoothError
    from esp32tl.interfaces.board import DEEPSLEEP_RESET as DEEPSLEEP_RESET
    from esp32tl.interfaces.board import POWERON_RESET as POWERON_RESET
    from esp32tl.interfaces.board import RESET_REASONS as RESET_REASONS
    from esp32tl.interfaces.board import Board as Board
    from esp32tl.interfaces.board import Boot as Boot
    from esp32tl.interfaces.board import Sleep as Sleep
    from esp32tl.interfaces.board import UnexpectedReset as UnexpectedReset
    from esp32tl.interfaces.board import UptimeZero as UptimeZero
    from esp32tl.interfaces.card_cache import CardCache as CardCache
    from esp32tl.interfaces.condition import Condition as Condition
    from esp32tl.interfaces.condition import condition as condition
    from esp32tl.interfaces.console import Console as Console
    from esp32tl.interfaces.console import ConsoleLine as ConsoleLine
    from esp32tl.interfaces.console import LineCondition as LineCondition
    from esp32tl.interfaces.display import Display as Display
    from esp32tl.interfaces.display import DisplayFrame as DisplayFrame
    from esp32tl.interfaces.display import DisplayImage as DisplayImage
    from esp32tl.interfaces.gnss import Gnss as Gnss
    from esp32tl.interfaces.i2c import I2cBus as I2cBus
    from esp32tl.interfaces.i2c import I2cDevice as I2cDevice
    from esp32tl.interfaces.i2c import I2cRead as I2cRead
    from esp32tl.interfaces.i2c import I2cWrite as I2cWrite
    from esp32tl.interfaces.lines import LineEvent as LineEvent
    from esp32tl.interfaces.lines import Lines as Lines
    from esp32tl.interfaces.lines import OutputLine as OutputLine
    from esp32tl.interfaces.modem import Modem as Modem
    from esp32tl.interfaces.sd_card import CardChange as CardChange
    from esp32tl.interfaces.sd_card import CardFault as CardFault
    from esp32tl.interfaces.sd_card import CardImage as CardImage
    from esp32tl.interfaces.sd_card import CardImageBuilder as CardImageBuilder
    from esp32tl.interfaces.sd_card import CardLayout as CardLayout
    from esp32tl.interfaces.sd_card import FaultedOperation as FaultedOperation
    from esp32tl.interfaces.sd_card import SdCard as SdCard
    from esp32tl.interfaces.uart import Source as Source
    from esp32tl.interfaces.uart import Uart as Uart
    from esp32tl.interfaces.wifi import AccessPoint as AccessPoint
    from esp32tl.interfaces.wifi import AirEvent as AirEvent
    from esp32tl.interfaces.wifi import EmulatedMacs as EmulatedMacs
    from esp32tl.interfaces.wifi import Nearby as Nearby
    from esp32tl.interfaces.wifi import StationConfig as StationConfig
    from esp32tl.interfaces.wifi import Wifi as Wifi
    from esp32tl.interfaces.wifi import emulated_macs as emulated_macs
    from esp32tl.matching import AT as AT
    from esp32tl.matching import GNSS as GNSS
    from esp32tl.matching import PMTK as PMTK
    from esp32tl.matching import UBX as UBX
    from esp32tl.matching import Protocol as Protocol
    from esp32tl.net import Internet as Internet
    from esp32tl.net import LinkChange as LinkChange
    from esp32tl.net.bridge import Bridge as Bridge
    from esp32tl.net.client import ConnectionEnded as ConnectionEnded
    from esp32tl.net.client import NotReachable as NotReachable
    from esp32tl.net.client import TcpConnection as TcpConnection
    from esp32tl.net.dhcp import Dhcp as Dhcp
    from esp32tl.net.dhcp import Lease as Lease
    from esp32tl.net.dns import Dns as Dns
    from esp32tl.net.dns import DnsQuestion as DnsQuestion
    from esp32tl.net.ethernet import Ethernet as Ethernet
    from esp32tl.net.handlers import Registration as Registration
    from esp32tl.net.http import HttpHangUp as HttpHangUp
    from esp32tl.net.http import HttpRequest as HttpRequest
    from esp32tl.net.http import HttpResponse as HttpResponse
    from esp32tl.net.http import HttpServer as HttpServer
    from esp32tl.net.http_client import ClientResponse as ClientResponse
    from esp32tl.net.http_client import HttpClient as HttpClient
    from esp32tl.net.http_client import HttpExchange as HttpExchange
    from esp32tl.net.ip import Connection as Connection
    from esp32tl.net.ip import DatagramService as DatagramService
    from esp32tl.net.ip import Network as Network
    from esp32tl.net.ip import StreamClose as StreamClose
    from esp32tl.net.ip import StreamService as StreamService
    from esp32tl.net.ip import TcpClient as TcpClient
    from esp32tl.net.mqtt import TEST_CLIENT as TEST_CLIENT
    from esp32tl.net.mqtt import Broker as Broker
    from esp32tl.net.mqtt import ConnackCode as ConnackCode
    from esp32tl.net.mqtt import Connect as Connect
    from esp32tl.net.mqtt import ConnectionAttempt as ConnectionAttempt
    from esp32tl.net.mqtt import ConnectionEnd as ConnectionEnd
    from esp32tl.net.mqtt import Delivery as Delivery
    from esp32tl.net.mqtt import Mark as Mark
    from esp32tl.net.mqtt import Message as Message
    from esp32tl.net.mqtt import MqttClient as MqttClient
    from esp32tl.net.mqtt import PacketKind as PacketKind
    from esp32tl.net.mqtt import Publication as Publication
    from esp32tl.net.mqtt import ReceivedPacket as ReceivedPacket
    from esp32tl.net.mqtt import RequestedFilter as RequestedFilter
    from esp32tl.net.mqtt import SessionState as SessionState
    from esp32tl.net.mqtt import SubscribeRequest as SubscribeRequest
    from esp32tl.net.ntp import Ntp as Ntp
    from esp32tl.net.ntp import NtpExchange as NtpExchange
    from esp32tl.net.ppp import Ppp as Ppp
    from esp32tl.net.station import HostLease as HostLease
    from esp32tl.net.station import Station as Station
    from esp32tl.net.tls import CertificateAuthority as CertificateAuthority
    from esp32tl.net.tls import Tls as Tls
    from esp32tl.net.websocket import WebSocketClose as WebSocketClose
    from esp32tl.net.websocket import WebSocketConnection as WebSocketConnection
    from esp32tl.net.websocket import WebSocketMessage as WebSocketMessage
    from esp32tl.net.websocket import WebSocketOpen as WebSocketOpen
    from esp32tl.net.websocket import WebSocketPong as WebSocketPong
    from esp32tl.net.websocket_server import WebSocketEndpoint as WebSocketEndpoint
    from esp32tl.net.websocket_server import WebSocketPeer as WebSocketPeer
    from esp32tl.sources.model import IdleFramedModel as IdleFramedModel
    from esp32tl.sources.model import Model as Model
    from esp32tl.sources.model import ReactiveModel as ReactiveModel
    from esp32tl.sources.model import Timed as Timed
    from esp32tl.sources.model import TimedAtRate as TimedAtRate
    from esp32tl.sources.model.gnss import CasicFrame as CasicFrame
    from esp32tl.sources.model.gnss import GnssReceiver as GnssReceiver
    from esp32tl.sources.model.gnss import ModelError as ModelError
    from esp32tl.sources.model.modem import ModeChange as ModeChange
    from esp32tl.sources.model.modem import Modem as ModemModel
    from esp32tl.sources.model.modem import ModemCommand as ModemCommand
    from esp32tl.sources.model.modem import ModemPower as ModemPower
    from esp32tl.sources.model.modem import ModemRestart as ModemRestart
    from esp32tl.sources.real import Real as Real
    from esp32tl.sources.replay import Replay as Replay
    from esp32tl.sources.replay import ReplayError as ReplayError
    from esp32tl.tap import Tap as Tap

# The module each name of `__all__` comes from, with `:` and the name it has there where that is
# another one.
_SOURCES = {
    "BackendError": "esp32tl.backends.esp32sim",
    "Air": "esp32tl.bluetooth.air",
    "AirError": "esp32tl.bluetooth.air",
    "Pairing": "esp32tl.bluetooth.controller",
    "UnderWay": "esp32tl.bluetooth.controller",
    "UnknownCommand": "esp32tl.bluetooth.controller",
    "GuestController": "esp32tl.bluetooth.guest",
    "Advertisement": "esp32tl.bluetooth.le",
    "BleCentral": "esp32tl.bluetooth.le",
    "BleDevice": "esp32tl.bluetooth.le",
    "BleError": "esp32tl.bluetooth.le",
    "BlePeripheral": "esp32tl.bluetooth.le",
    "Disconnection": "esp32tl.bluetooth.le",
    "DiscoveredCharacteristic": "esp32tl.bluetooth.le",
    "DiscoveredService": "esp32tl.bluetooth.le",
    "Discovery": "esp32tl.bluetooth.le",
    "GattCharacteristic": "esp32tl.bluetooth.le",
    "GattRead": "esp32tl.bluetooth.le",
    "GattService": "esp32tl.bluetooth.le",
    "GattWrite": "esp32tl.bluetooth.le",
    "LeConnection": "esp32tl.bluetooth.le",
    "LeEvent": "esp32tl.bluetooth.le",
    "LePairing": "esp32tl.bluetooth.le",
    "Notification": "esp32tl.bluetooth.le",
    "Subscription": "esp32tl.bluetooth.le",
    "BluetoothDevice": "esp32tl.bluetooth.peer",
    "ChannelEvent": "esp32tl.bluetooth.peer",
    "PeerError": "esp32tl.bluetooth.peer",
    "Refusal": "esp32tl.bluetooth.peer",
    "SppPeer": "esp32tl.bluetooth.peer",
    "WrittenLine": "esp32tl.bluetooth.peer",
    "BoardProfile": "esp32tl.boards",
    "I2cRoute": "esp32tl.boards",
    "LineRoute": "esp32tl.boards",
    "ProfileError": "esp32tl.boards",
    "SdCardRoute": "esp32tl.boards",
    "UartRoute": "esp32tl.boards",
    "Build": "esp32tl.build",
    "FlashFile": "esp32tl.build",
    "FlashSnapshot": "esp32tl.flash",
    "Namespaces": "esp32tl.flash",
    "OtaData": "esp32tl.flash",
    "OtaEntry": "esp32tl.flash",
    "Partition": "esp32tl.flash",
    "Typed": "esp32tl.flash",
    "i8": "esp32tl.flash",
    "i16": "esp32tl.flash",
    "i32": "esp32tl.flash",
    "i64": "esp32tl.flash",
    "u8": "esp32tl.flash",
    "u16": "esp32tl.flash",
    "u32": "esp32tl.flash",
    "u64": "esp32tl.flash",
    "BoardOff": "esp32tl.interfaces",
    "NeverHappened": "esp32tl.interfaces",
    "RunEnded": "esp32tl.interfaces",
    "SourceError": "esp32tl.interfaces",
    "Bluetooth": "esp32tl.interfaces.bluetooth",
    "BluetoothError": "esp32tl.interfaces.bluetooth",
    "DEEPSLEEP_RESET": "esp32tl.interfaces.board",
    "POWERON_RESET": "esp32tl.interfaces.board",
    "RESET_REASONS": "esp32tl.interfaces.board",
    "Board": "esp32tl.interfaces.board",
    "Boot": "esp32tl.interfaces.board",
    "Sleep": "esp32tl.interfaces.board",
    "UnexpectedReset": "esp32tl.interfaces.board",
    "UptimeZero": "esp32tl.interfaces.board",
    "CardCache": "esp32tl.interfaces.card_cache",
    "Condition": "esp32tl.interfaces.condition",
    "condition": "esp32tl.interfaces.condition",
    "Console": "esp32tl.interfaces.console",
    "ConsoleLine": "esp32tl.interfaces.console",
    "LineCondition": "esp32tl.interfaces.console",
    "Display": "esp32tl.interfaces.display",
    "DisplayFrame": "esp32tl.interfaces.display",
    "DisplayImage": "esp32tl.interfaces.display",
    "Gnss": "esp32tl.interfaces.gnss",
    "I2cBus": "esp32tl.interfaces.i2c",
    "I2cDevice": "esp32tl.interfaces.i2c",
    "I2cRead": "esp32tl.interfaces.i2c",
    "I2cWrite": "esp32tl.interfaces.i2c",
    "LineEvent": "esp32tl.interfaces.lines",
    "Lines": "esp32tl.interfaces.lines",
    "OutputLine": "esp32tl.interfaces.lines",
    "Modem": "esp32tl.interfaces.modem",
    "CardChange": "esp32tl.interfaces.sd_card",
    "CardFault": "esp32tl.interfaces.sd_card",
    "CardImage": "esp32tl.interfaces.sd_card",
    "CardImageBuilder": "esp32tl.interfaces.sd_card",
    "CardLayout": "esp32tl.interfaces.sd_card",
    "FaultedOperation": "esp32tl.interfaces.sd_card",
    "SdCard": "esp32tl.interfaces.sd_card",
    "Source": "esp32tl.interfaces.uart",
    "Uart": "esp32tl.interfaces.uart",
    "AccessPoint": "esp32tl.interfaces.wifi",
    "AirEvent": "esp32tl.interfaces.wifi",
    "EmulatedMacs": "esp32tl.interfaces.wifi",
    "Nearby": "esp32tl.interfaces.wifi",
    "StationConfig": "esp32tl.interfaces.wifi",
    "Wifi": "esp32tl.interfaces.wifi",
    "emulated_macs": "esp32tl.interfaces.wifi",
    "AT": "esp32tl.matching",
    "GNSS": "esp32tl.matching",
    "PMTK": "esp32tl.matching",
    "UBX": "esp32tl.matching",
    "Protocol": "esp32tl.matching",
    "Internet": "esp32tl.net",
    "LinkChange": "esp32tl.net",
    "Bridge": "esp32tl.net.bridge",
    "ConnectionEnded": "esp32tl.net.client",
    "NotReachable": "esp32tl.net.client",
    "TcpConnection": "esp32tl.net.client",
    "Dhcp": "esp32tl.net.dhcp",
    "Lease": "esp32tl.net.dhcp",
    "Dns": "esp32tl.net.dns",
    "DnsQuestion": "esp32tl.net.dns",
    "Ethernet": "esp32tl.net.ethernet",
    "Registration": "esp32tl.net.handlers",
    "HttpHangUp": "esp32tl.net.http",
    "HttpRequest": "esp32tl.net.http",
    "HttpResponse": "esp32tl.net.http",
    "HttpServer": "esp32tl.net.http",
    "ClientResponse": "esp32tl.net.http_client",
    "HttpClient": "esp32tl.net.http_client",
    "HttpExchange": "esp32tl.net.http_client",
    "Connection": "esp32tl.net.ip",
    "DatagramService": "esp32tl.net.ip",
    "Network": "esp32tl.net.ip",
    "StreamClose": "esp32tl.net.ip",
    "StreamService": "esp32tl.net.ip",
    "TcpClient": "esp32tl.net.ip",
    "TEST_CLIENT": "esp32tl.net.mqtt",
    "Broker": "esp32tl.net.mqtt",
    "ConnackCode": "esp32tl.net.mqtt",
    "Connect": "esp32tl.net.mqtt",
    "ConnectionAttempt": "esp32tl.net.mqtt",
    "ConnectionEnd": "esp32tl.net.mqtt",
    "Delivery": "esp32tl.net.mqtt",
    "Mark": "esp32tl.net.mqtt",
    "Message": "esp32tl.net.mqtt",
    "MqttClient": "esp32tl.net.mqtt",
    "PacketKind": "esp32tl.net.mqtt",
    "Publication": "esp32tl.net.mqtt",
    "ReceivedPacket": "esp32tl.net.mqtt",
    "RequestedFilter": "esp32tl.net.mqtt",
    "SessionState": "esp32tl.net.mqtt",
    "SubscribeRequest": "esp32tl.net.mqtt",
    "Ntp": "esp32tl.net.ntp",
    "NtpExchange": "esp32tl.net.ntp",
    "Ppp": "esp32tl.net.ppp",
    "HostLease": "esp32tl.net.station",
    "Station": "esp32tl.net.station",
    "CertificateAuthority": "esp32tl.net.tls",
    "Tls": "esp32tl.net.tls",
    "WebSocketClose": "esp32tl.net.websocket",
    "WebSocketConnection": "esp32tl.net.websocket",
    "WebSocketMessage": "esp32tl.net.websocket",
    "WebSocketOpen": "esp32tl.net.websocket",
    "WebSocketPong": "esp32tl.net.websocket",
    "WebSocketEndpoint": "esp32tl.net.websocket_server",
    "WebSocketPeer": "esp32tl.net.websocket_server",
    "IdleFramedModel": "esp32tl.sources.model",
    "Model": "esp32tl.sources.model",
    "ReactiveModel": "esp32tl.sources.model",
    "Timed": "esp32tl.sources.model",
    "TimedAtRate": "esp32tl.sources.model",
    "CasicFrame": "esp32tl.sources.model.gnss",
    "GnssReceiver": "esp32tl.sources.model.gnss",
    "ModelError": "esp32tl.sources.model.gnss",
    "ModeChange": "esp32tl.sources.model.modem",
    "ModemModel": "esp32tl.sources.model.modem:Modem",
    "ModemCommand": "esp32tl.sources.model.modem",
    "ModemPower": "esp32tl.sources.model.modem",
    "ModemRestart": "esp32tl.sources.model.modem",
    "Real": "esp32tl.sources.real",
    "Replay": "esp32tl.sources.replay",
    "ReplayError": "esp32tl.sources.replay",
    "Tap": "esp32tl.tap",
}

__all__ = [
    "AT",
    "DEEPSLEEP_RESET",
    "GNSS",
    "PMTK",
    "POWERON_RESET",
    "RESET_REASONS",
    "TEST_CLIENT",
    "UBX",
    "AccessPoint",
    "Advertisement",
    "Air",
    "AirError",
    "AirEvent",
    "BackendError",
    "BleCentral",
    "BleDevice",
    "BleError",
    "BlePeripheral",
    "Bluetooth",
    "BluetoothDevice",
    "BluetoothError",
    "Board",
    "BoardOff",
    "BoardProfile",
    "Boot",
    "Bridge",
    "Broker",
    "Build",
    "CardCache",
    "CardChange",
    "CardFault",
    "CardImage",
    "CardImageBuilder",
    "CardLayout",
    "CasicFrame",
    "CertificateAuthority",
    "ChannelEvent",
    "ClientResponse",
    "Condition",
    "ConnackCode",
    "Connect",
    "Connection",
    "ConnectionAttempt",
    "ConnectionEnd",
    "ConnectionEnded",
    "Console",
    "ConsoleLine",
    "DatagramService",
    "Delivery",
    "Dhcp",
    "Disconnection",
    "DiscoveredCharacteristic",
    "DiscoveredService",
    "Discovery",
    "Display",
    "DisplayFrame",
    "DisplayImage",
    "Dns",
    "DnsQuestion",
    "EmulatedMacs",
    "Ethernet",
    "FaultedOperation",
    "FlashFile",
    "FlashSnapshot",
    "GattCharacteristic",
    "GattRead",
    "GattService",
    "GattWrite",
    "Gnss",
    "GnssReceiver",
    "GuestController",
    "HostLease",
    "HttpClient",
    "HttpExchange",
    "HttpHangUp",
    "HttpRequest",
    "HttpResponse",
    "HttpServer",
    "I2cBus",
    "I2cDevice",
    "I2cRead",
    "I2cRoute",
    "I2cWrite",
    "IdleFramedModel",
    "Internet",
    "LeConnection",
    "LeEvent",
    "LePairing",
    "Lease",
    "LineCondition",
    "LineEvent",
    "LineRoute",
    "Lines",
    "LinkChange",
    "Mark",
    "Message",
    "ModeChange",
    "Model",
    "ModelError",
    "Modem",
    "ModemCommand",
    "ModemModel",
    "ModemPower",
    "ModemRestart",
    "MqttClient",
    "Namespaces",
    "Nearby",
    "Network",
    "NeverHappened",
    "NotReachable",
    "Notification",
    "Ntp",
    "NtpExchange",
    "OtaData",
    "OtaEntry",
    "OutputLine",
    "PacketKind",
    "Pairing",
    "Partition",
    "PeerError",
    "Ppp",
    "ProfileError",
    "Protocol",
    "Publication",
    "ReactiveModel",
    "Real",
    "ReceivedPacket",
    "Refusal",
    "Registration",
    "Replay",
    "ReplayError",
    "RequestedFilter",
    "RunEnded",
    "SdCard",
    "SdCardRoute",
    "SessionState",
    "Sleep",
    "Source",
    "SourceError",
    "SppPeer",
    "Station",
    "StationConfig",
    "StreamClose",
    "StreamService",
    "SubscribeRequest",
    "Subscription",
    "Tap",
    "TcpClient",
    "TcpConnection",
    "Timed",
    "TimedAtRate",
    "Tls",
    "Typed",
    "Uart",
    "UartRoute",
    "UnderWay",
    "UnexpectedReset",
    "UnknownCommand",
    "UptimeZero",
    "WebSocketClose",
    "WebSocketConnection",
    "WebSocketEndpoint",
    "WebSocketMessage",
    "WebSocketOpen",
    "WebSocketPeer",
    "WebSocketPong",
    "Wifi",
    "WrittenLine",
    "condition",
    "emulated_macs",
    "i8",
    "i16",
    "i32",
    "i64",
    "u8",
    "u16",
    "u32",
    "u64",
]


def _load(name: str) -> object:
    """The module's `__getattr__`: the public name or public module `name`, imported now, or the
    version, read now, and kept in the module's globals, so that the next use does not come here."""
    value: object
    if name in ("recording", "units"):
        return _import_module(f"{__name__}.{name}")  # which sets it on this module
    if name == "__version__":
        # Not at the top: importlib.metadata, with email and zipfile, is 10 to 15 ms of CPU.
        from importlib.metadata import version

        value = version("esp32tl")
    elif name in _SOURCES:
        module, _, original = _SOURCES[name].partition(":")
        value = getattr(_import_module(module), original or name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


# Out of type checkers' sight: with a `__getattr__`, mypy takes any name for an attribute of the
# module, a misspelt one too.
if not _typing.TYPE_CHECKING:
    __getattr__ = _load


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__, "__version__", "recording", "units"})
