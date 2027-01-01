"""The validation images as `make firmware` built them (plan M0), or as the CI test jobs
receive them from the firmware job: what the backend will flash into the runner."""

import json
import re
import warnings
from pathlib import Path

import pytest
from pytest_embedded_idf.app import IdfApp

from esp32tl import boards
from esp32tl.build import (
    BOOTLOADER_OFFSETS,
    HEADER_SIZE,
    PLATFORMIO,
    Build,
    flash_size,
    load,
)

FIRMWARE = Path(__file__).resolve().parent.parent / "firmware"


def pinned(chip: str = "esp32") -> tuple[str, str]:
    """The ESP-IDF version and container that firmware/build.sh pins for `chip`: v5.5.x's for the
    ESP32-C6 and the ESP32-P4 (V55_), its own for the ESP32-S31 (S31_), the one of every other chip
    otherwise."""
    prefix = {"esp32c6": "V55_", "esp32p4": "V55_", "esp32s31": "S31_"}.get(chip, "")
    script = (FIRMWARE / "build.sh").read_text()
    version = re.search(rf"^{prefix}IDF_VERSION=(\S+)$", script, re.MULTILINE)
    container = re.search(rf"^{prefix}CONTAINER=(\S+)$", script, re.MULTILINE)
    assert version is not None and container is not None, (
        f"firmware/build.sh no longer sets {prefix}IDF_VERSION= and {prefix}CONTAINER= on lines"
        " of their own"
    )
    return version[1], container[1].replace(f"${prefix}IDF_VERSION", version[1])


def idf_app(image: str, build_dir: str = "build") -> IdfApp:
    """The image's build, which has to be finished and, unless it was built with IDF_LOCAL=1,
    built in the container build.sh pins now for its chip. A local build passes, with a
    warning."""
    build = FIRMWARE / image / build_dir
    if not (build / "esp32tl-built").is_file():
        pytest.fail(f"{build} holds no finished build: run make firmware", pytrace=False)
    how = json.loads((build / "esp32tl-build.json").read_text())
    idf_version, container = pinned(build_dir.removeprefix("build-") or "esp32")
    if how["container"] is None:
        warnings.warn(
            f"{image} was built with a local ESP-IDF {how['idf_version']}, not in {container}",
            stacklevel=2,
        )
    elif (how["container"], how["idf_version"]) != (container, idf_version):
        pytest.fail(
            f"{image} was built in {how['container']} (ESP-IDF {how['idf_version']}),"
            f" not in {container} ({idf_version}): run make firmware",
            pytrace=False,
        )
    return IdfApp(str(FIRMWARE / image), build_dir=str(build))


def test_hello_world_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("hello_world")
    build = FIRMWARE / "hello_world" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("hello_world.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)
    assert app.elf_file == str((build / "hello_world.elf").resolve())


# The images firmware/build.sh --chips builds, as build directories.
CHIP_IMAGES = [
    (image, chip)
    for chip in ("esp32s3", "esp32c3", "esp32c6")
    for image in (
        "hello_world",
        "console_repl",
        "gpio_echo",
        "nmea_reader",
        "nvs_reader",
        "http_request",
        "softap",
        "softap_fallback",
    )
] + [("hello_world_psram", "esp32s3")]
CHIP_IMAGES += [
    (image, chip)
    for chip in ("esp32s3", "esp32c3", "esp32c6")
    for image in ("gatt_server", "gatt_client", "gatt_security_server")
]
CHIP_IMAGES += [("hello_world_8mb", chip) for chip in ("esp32s3", "esp32c3", "esp32c6")]
CHIP_IMAGES += [("console_repl_usb", chip) for chip in ("esp32s3", "esp32c3", "esp32c6")]
CHIP_IMAGES += [
    (image, chip)
    for chip in ("esp32p4", "esp32s31")
    for image in (
        "hello_world",
        "console_repl",
        "console_repl_usb",
        "gpio_echo",
        "nvs_reader",
        "hello_world_psram",
    )
] + [("hello_world_rev1", "esp32p4")]
CHIP_IMAGES += [
    ("reset_reasons", chip) for chip in ("esp32s3", "esp32c3", "esp32c6", "esp32p4", "esp32s31")
]
CHIP_IMAGES += [("timer_wake", chip) for chip in ("esp32s3", "esp32c3", "esp32c6")]
CHIP_IMAGES += [("i2c_devices", chip) for chip in ("esp32s3", "esp32c3", "esp32c6")]
CHIP_IMAGES += [
    (image, "esp32s3") for image in ("rgb_panel", "rgb_panel_psram", "rgb_panel_bounce")
]
CHIP_IMAGES += [("persistence", "esp32s31")]


@pytest.mark.parametrize("chip", ["esp32s3", "esp32c3", "esp32c6", "esp32p4", "esp32s31"])
def test_console_repl_usb_has_its_console_on_usb_serial_jtag_alone(chip: str) -> None:
    sdkconfig = json.loads(
        (FIRMWARE / "console_repl_usb" / f"build-{chip}" / "config" / "sdkconfig.json").read_text()
    )
    assert sdkconfig["ESP_CONSOLE_USB_SERIAL_JTAG"] is True
    assert sdkconfig["ESP_CONSOLE_UART_DEFAULT"] is False
    assert sdkconfig["ESP_CONSOLE_SECONDARY_NONE"] is True


@pytest.mark.parametrize(("image", "chip"), CHIP_IMAGES, ids=lambda v: str(v))
def test_a_chip_s_image_is_built_for_it_with_the_chip_s_bootloader_offset(
    image: str, chip: str
) -> None:
    app = idf_app(image, f"build-{chip}")
    build = FIRMWARE / image / f"build-{chip}"
    assert app.target == chip
    assert json.loads((build / "esp32tl-build.json").read_text())["target"] == chip
    offsets = [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files]
    # 0x2000 on the P4 and the S31, 0x0 on the S3, C3 and C6 (build.BOOTLOADER_OFFSETS)
    assert offsets[:2] == [
        (BOOTLOADER_OFFSETS.get(chip, 0x0), Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


@pytest.mark.parametrize("build_dir", ["build", "build-esp32s3", "build-esp32c3", "build-esp32c6"])
def test_the_8_mb_image_s_headers_give_8_mb_on_every_chip(build_dir: str) -> None:
    idf_app("hello_world_8mb", build_dir)
    build = FIRMWARE / "hello_world_8mb" / build_dir
    sdkconfig = json.loads((build / "config" / "sdkconfig.json").read_text())
    assert sdkconfig["ESPTOOLPY_FLASHSIZE"] == "8MB"
    for image in (build / "bootloader" / "bootloader.bin", build / "hello_world.bin"):
        assert flash_size(image.read_bytes()[:HEADER_SIZE]) == 8


def test_the_s3_s_psram_image_asks_for_octal_psram() -> None:
    sdkconfig = json.loads(
        (FIRMWARE / "hello_world_psram" / "build-esp32s3" / "config" / "sdkconfig.json").read_text()
    )
    assert (sdkconfig["SPIRAM"], sdkconfig["SPIRAM_MODE_OCT"]) == (True, True)


def test_rgb_panel_psram_has_its_frame_buffers_in_octal_psram_and_rgb_panel_not() -> None:
    def sdkconfig(image: str) -> dict[str, object]:
        path = FIRMWARE / image / "build-esp32s3" / "config" / "sdkconfig.json"
        config: dict[str, object] = json.loads(path.read_text())
        return config

    psram = sdkconfig("rgb_panel_psram")
    assert (psram["SPIRAM"], psram["SPIRAM_MODE_OCT"], psram["RGB_PANEL_FB_IN_PSRAM"]) == (
        True,
        True,
        True,
    )
    assert "RGB_PANEL_FB_IN_PSRAM" not in sdkconfig("rgb_panel")


def test_rgb_panel_bounce_is_an_800_x_480_panel_behind_bounce_buffers() -> None:
    path = FIRMWARE / "rgb_panel_bounce" / "build-esp32s3" / "config" / "sdkconfig.json"
    config = json.loads(path.read_text())
    assert (config["SPIRAM"], config["SPIRAM_MODE_OCT"], config["RGB_PANEL_FB_IN_PSRAM"]) == (
        True,
        True,
        True,
    )
    assert (
        config["RGB_PANEL_WIDTH"],
        config["RGB_PANEL_HEIGHT"],
        config["RGB_PANEL_PCLK_HZ"],
        config["RGB_PANEL_VSYNC_PULSE"],
        config["RGB_PANEL_VSYNC_PORCH"],
        config["RGB_PANEL_BOUNCE_LINES"],
    ) == (800, 480, 16_000_000, 4, 16, 10)
    # as ESP-IDF's own rgb_panel example has them for bounce buffers
    assert (config["ESP_DEFAULT_CPU_FREQ_MHZ"], config["SPIRAM_SPEED"]) == (240, 80)


@pytest.mark.parametrize("chip", ["esp32p4", "esp32s31"])
def test_the_p4_and_s31_psram_images_have_the_psram_driver(chip: str) -> None:
    sdkconfig = json.loads(
        (FIRMWARE / "hello_world_psram" / f"build-{chip}" / "config" / "sdkconfig.json").read_text()
    )
    assert sdkconfig["SPIRAM"] is True


@pytest.mark.parametrize(("image", "min_rev"), [("hello_world", 301), ("hello_world_rev1", 100)])
def test_the_p4_images_are_for_rev_3_but_the_rev1_one(image: str, min_rev: int) -> None:
    build = FIRMWARE / image / "build-esp32p4"
    for path in (build / "bootloader" / "bootloader.bin", build / "hello_world.bin"):
        header = path.read_bytes()[:HEADER_SIZE]
        assert int.from_bytes(header[15:17], "little") == min_rev, path


@pytest.mark.parametrize("chip", ["esp32s3", "esp32c3", "esp32c6", "esp32p4", "esp32s31"])
def test_gpio_echo_takes_the_devkit_echo_lines_from_sdkconfig(chip: str) -> None:
    sdkconfig = json.loads(
        (FIRMWARE / "gpio_echo" / f"build-{chip}" / "config" / "sdkconfig.json").read_text()
    )
    assert (sdkconfig["GPIO_ECHO_IN_PIN"], sdkconfig["GPIO_ECHO_OUT_PIN"]) == (6, 7)
    echo = boards.profile(
        {
            "esp32s3": "esp32-s3-devkitc",
            "esp32c3": "esp32-c3-devkitm",
            "esp32c6": "esp32-c6-devkitc",
            "esp32p4": "esp32-p4-function-ev-board",
            "esp32s31": "esp32-s31-module",
        }[chip]
    ).lines["echo"]
    assert (echo["in"].pin, echo["out"].pin) == (6, 7)


def test_nmea_reader_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("nmea_reader")
    build = FIRMWARE / "nmea_reader" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("nmea_reader.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)
    assert app.elf_file == str((build / "nmea_reader.elf").resolve())


def test_nmea_reader_takes_the_devkit_gnss_route_from_sdkconfig() -> None:
    config = idf_app("nmea_reader").sdkconfig
    assert config["NMEA_READER_UART_PORT"] == 1
    assert config["NMEA_READER_UART_RX_PIN"] == 5
    assert config["NMEA_READER_UART_TX_PIN"] == 4
    assert config["NMEA_READER_UART_BAUD"] == 9600


def test_gpio_echo_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("gpio_echo")
    build = FIRMWARE / "gpio_echo" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("gpio_echo.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_gpio_echo_takes_the_lilygo_modem_lines_from_sdkconfig() -> None:
    config = idf_app("gpio_echo").sdkconfig
    assert config["GPIO_ECHO_IN_PIN"] == 33
    assert config["GPIO_ECHO_OUT_PIN"] == 4


def test_sdspi_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("sdspi")
    build = FIRMWARE / "sdspi" / "build"
    assert app.target == "esp32"
    # the example's project is called sd_card
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("sd_card.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)
    assert app.elf_file == str((build / "sd_card.elf").resolve())


def test_sd_remount_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("sd_remount")
    build = FIRMWARE / "sd_remount" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("sd_remount.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)
    assert app.elf_file == str((build / "sd_remount.elf").resolve())


def test_sd_remount_takes_the_devkit_sd_card_slot() -> None:
    # its pins are in its source, as the logger example's are
    source = (FIRMWARE / "sd_remount" / "main" / "main.c").read_text()
    slot = boards.profile("esp32-devkitc").sd_card
    assert slot is not None
    for name, pin in [("mosi", slot.mosi), ("miso", slot.miso), ("sclk", slot.sclk)]:
        assert f".{name}_io_num = {pin}," in source
    assert f"slot.gpio_cs = {slot.cs};" in source


def test_sdspi_takes_the_devkit_sd_card_slot_from_sdkconfig() -> None:
    config = idf_app("sdspi").sdkconfig
    slot = boards.profile("esp32-devkitc").sd_card
    assert slot is not None
    pins = ("EXAMPLE_PIN_CLK", "EXAMPLE_PIN_MOSI", "EXAMPLE_PIN_MISO", "EXAMPLE_PIN_CS")
    assert [config[pin] for pin in pins] == [slot.sclk, slot.mosi, slot.miso, slot.cs]
    # unmodified: a card it cannot mount stays as it is
    assert config["EXAMPLE_FORMAT_IF_MOUNT_FAILED"] is False
    assert config["EXAMPLE_FORMAT_SD_CARD"] is False


def test_nvs_reader_has_a_writable_nvs_partition() -> None:
    from esp32tl.flash import partitions

    app = idf_app("nvs_reader")
    assert app.target == "esp32"
    table = next(
        Path(f.file_path) for f in app.flash_files if f.file_path.endswith("partition-table.bin")
    )
    nvs = partitions(table.read_bytes())["nvs"]
    assert (nvs.type, nvs.subtype, nvs.offset, nvs.size, nvs.flags) == (1, 2, 0x9000, 0x6000, 0)


def test_persistence_has_a_writable_nvs_partition_where_its_boots_are_counted() -> None:
    from esp32tl.flash import partitions

    app = idf_app("persistence")
    assert app.target == "esp32"
    table = next(
        Path(f.file_path) for f in app.flash_files if f.file_path.endswith("partition-table.bin")
    )
    nvs = partitions(table.read_bytes())["nvs"]
    assert (nvs.type, nvs.subtype, nvs.offset, nvs.size, nvs.flags) == (1, 2, 0x9000, 0x6000, 0)
    # nothing of the build is at the partition: the boots counted there are the run's own
    assert all(f.offset != nvs.offset for f in app.flash_files)


def test_modem_recovery_has_the_classic_layout_and_ppp() -> None:
    app = idf_app("modem_recovery")
    build = FIRMWARE / "modem_recovery" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("modem_recovery.bin")),
    ]
    assert app.sdkconfig["LWIP_PPP_SUPPORT"] is True


def test_ota_state_has_a_factory_app_two_slots_and_the_initial_ota_data() -> None:
    from esp32tl.flash import partitions

    app = idf_app("ota_state")
    assert app.target == "esp32"
    table = next(
        Path(f.file_path) for f in app.flash_files if f.file_path.endswith("partition-table.bin")
    )
    found = partitions(table.read_bytes())
    assert [(p.name, p.type, p.subtype) for p in found.values()] == [
        ("nvs", 1, 2),
        ("otadata", 1, 0),
        ("phy_init", 1, 1),
        ("factory", 0, 0),
        ("ota_0", 0, 0x10),
        ("ota_1", 0, 0x11),
    ]
    # flashed erased: a first boot from the factory app, with no OTA entry
    data = next(f for f in app.flash_files if f.offset == found["otadata"].offset)
    assert Path(data.file_path).read_bytes() == b"\xff" * 0x2000
    sdkconfig = (FIRMWARE / "ota_state" / "build" / "config" / "sdkconfig.json").read_text()
    assert json.loads(sdkconfig)["BOOTLOADER_APP_ROLLBACK_ENABLE"] is True


def test_pppos_client_has_the_classic_layout_and_lilygo_route() -> None:
    app = idf_app("pppos_client")
    build = FIRMWARE / "pppos_client" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("pppos_client.bin")),
    ]
    route = boards.profile("lilygo-t-a7670g-r2").uart["modem"]
    config = app.sdkconfig
    assert config["EXAMPLE_MODEM_DEVICE_SIM7600"] is True
    assert config["EXAMPLE_MODEM_UART_TX_PIN"] == route.tx
    assert config["EXAMPLE_MODEM_UART_RX_PIN"] == route.rx
    assert config["EXAMPLE_FLOW_CONTROL_NONE"] is True
    assert config["EXAMPLE_MQTT_BROKER_URI"] == "mqtt://mqtt.eclipseprojects.io"
    assert config["LWIP_PPP_SUPPORT"] is True
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_mqtt_session_has_the_classic_layout() -> None:
    app = idf_app("mqtt_session")
    build = FIRMWARE / "mqtt_session" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("mqtt_session.bin")),
    ]
    assert app.sdkconfig["LWIP_PPP_SUPPORT"] is True
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_http_request_is_esp_idfs_example_with_its_default_wifi() -> None:
    app = idf_app("http_request")
    build = FIRMWARE / "http_request" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("http_request.bin")),
    ]
    # unmodified: ESP-IDF's defaults, which the tests' access point takes
    config = app.sdkconfig
    assert config["EXAMPLE_CONNECT_WIFI"] is True
    assert config["EXAMPLE_WIFI_SSID"] == "myssid"
    assert config["EXAMPLE_WIFI_PASSWORD"] == "mypassword"
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_http_server_is_a_wifi_station_with_esp_http_server() -> None:
    app = idf_app("http_server")
    build = FIRMWARE / "http_server" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("http_server.bin")),
    ]
    # ESP-IDF's default limit on a request's head, which the tests' requests stay under
    assert app.sdkconfig["HTTPD_MAX_REQ_HDR_LEN"] == 512
    # /ws needs esp_http_server's WebSocket support
    assert app.sdkconfig["HTTPD_WS_SUPPORT"] is True
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_websocket_client_is_a_wifi_station_with_esp_websocket_client() -> None:
    app = idf_app("websocket_client")
    build = FIRMWARE / "websocket_client" / "build"
    assert app.target == "esp32"
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("websocket_client.bin")),
    ]
    # esp_websocket_client is built only with ESP-IDF's WebSocket transport
    assert app.sdkconfig["WS_TRANSPORT"] is True
    assert all(Path(f.file_path).is_file() for f in app.flash_files)


def test_bt_spp_initiator_has_the_classic_esp32_flash_layout() -> None:
    app = idf_app("bt_spp_initiator")
    build = FIRMWARE / "bt_spp_initiator" / "build"
    assert app.target == "esp32"
    # the example's project is called bt_spp_initiator_demo
    assert [(f.offset, Path(f.file_path).relative_to(build)) for f in app.flash_files] == [
        (0x1000, Path("bootloader/bootloader.bin")),
        (0x8000, Path("partition_table/partition-table.bin")),
        (0x10000, Path("bt_spp_initiator_demo.bin")),
    ]
    assert all(Path(f.file_path).is_file() for f in app.flash_files)
    # the runner's --bt reads the VHCI hooks' addresses from it
    assert app.elf_file == str((build / "bt_spp_initiator_demo.elf").resolve())


def test_bt_spp_initiator_runs_its_controller_for_classic_alone() -> None:
    config = idf_app("bt_spp_initiator").sdkconfig
    # mode 2 at esp_bt_controller_enable, which esp32sim takes from mikroverk/esp32sim#347 on
    assert config["BTDM_CTRL_MODE_BR_EDR_ONLY"] is True
    assert config["BT_CLASSIC_ENABLED"] is True and config["BT_SPP_ENABLED"] is True
    assert config["EXAMPLE_PEER_DEVICE_NAME"] == "ESP_SPP_ACCEPTOR"


def test_bt_spp_initiator_psram_is_the_example_with_bluedroid_allocating_from_psram() -> None:
    config = idf_app("bt_spp_initiator_psram").sdkconfig
    # the example's own options, then firmware/bt_spp_initiator_psram/sdkconfig.defaults
    assert config["BTDM_CTRL_MODE_BR_EDR_ONLY"] is True
    assert config["BT_CLASSIC_ENABLED"] is True and config["BT_SPP_ENABLED"] is True
    assert config["SPIRAM"] is True and config["SPIRAM_USE_MALLOC"] is True
    assert config["BT_ALLOCATION_FROM_SPIRAM_FIRST"] is True
    build = FIRMWARE / "bt_spp_initiator_psram" / "build"
    assert idf_app("bt_spp_initiator_psram").elf_file == str(
        (build / "bt_spp_initiator_demo.elf").resolve()
    )


def pinned_platformio() -> tuple[str, str]:
    """The pioarduino version and container that firmware/build-platformio.sh pins."""
    script = (FIRMWARE / "build-platformio.sh").read_text()
    version = re.search(r"^PIOARDUINO_VERSION=(\S+)$", script, re.MULTILINE)
    container = re.search(r"^CONTAINER=(\S+)$", script, re.MULTILINE)
    assert version is not None and container is not None, (
        "firmware/build-platformio.sh no longer sets PIOARDUINO_VERSION= and CONTAINER= on lines"
        " of their own"
    )
    return version[1], container[1]


def platformio_build(image: str, env: str = "esp32dev", chip: str = "esp32") -> Build:
    """The PlatformIO image's build in its environment `env`, for `chip`, as `idf_app` takes an
    ESP-IDF one: finished and, unless it was built with PIO_LOCAL=1, built in the container
    build-platformio.sh pins now, with the platform its platformio.ini pins now."""
    directory = FIRMWARE / image / ".pio" / "build" / env
    if not (directory / "esp32tl-built").is_file():
        pytest.fail(f"{directory} holds no finished build: run make firmware", pytrace=False)
    how = json.loads((directory / "esp32tl-build.json").read_text())
    version, container = pinned_platformio()
    ini = (FIRMWARE / image / "platformio.ini").read_text()
    platform = re.search(r"^platform *= *(\S+)$", ini, re.MULTILINE)
    assert platform is not None
    if how["platform"] != platform[1]:
        pytest.fail(
            f"{image} was built with {how['platform']}, not {platform[1]}: run make firmware",
            pytrace=False,
        )
    if how["container"] is None:
        warnings.warn(
            f"{image} was built with a local PlatformIO Core {how['platformio']},"
            f" not in {container}",
            stacklevel=2,
        )
    elif (how["container"], how["platformio"]) != (container, version):
        pytest.fail(
            f"{image} was built in {how['container']} (PlatformIO Core {how['platformio']}),"
            f" not in {container} ({version}): run make firmware",
            pytrace=False,
        )
    return load(str(FIRMWARE / image), directory.resolve(), chip=chip)


def test_arduino_shell_s_s3_usb_environment_is_an_s3_image_of_8_mb_from_0x0() -> None:
    loaded = platformio_build("arduino_shell", "esp32s3_usb", "esp32s3")
    assert (loaded.kind, loaded.chip) == (PLATFORMIO, "esp32s3")
    assert [(f.offset, f.path.name) for f in loaded.flash_files] == [(0, "firmware.factory.bin")]
    # the image header's flash size, the high nibble of byte 3: 3 is 8 MB, the devkit's, which the
    # backend gives the runner for a profile without flash_mb
    assert loaded.app_image is not None
    assert loaded.app_image.read_bytes()[3] >> 4 == 3


def test_arduino_shell_is_a_platformio_build_of_the_whole_flash() -> None:
    loaded = platformio_build("arduino_shell")
    directory = FIRMWARE / "arduino_shell" / ".pio" / "build" / "esp32dev"
    assert (loaded.kind, loaded.chip) == (PLATFORMIO, "esp32")
    # pioarduino merges the bootloader, the table, boot_app0.bin and the application from 0x0
    assert [(f.offset, f.path.name) for f in loaded.flash_files] == [(0, "firmware.factory.bin")]
    assert loaded.partition_table == 0x8000
    assert loaded.app_image == (directory / "firmware.bin").resolve()
    assert loaded.elf == (directory / "firmware.elf").resolve()


def test_arduino_shell_has_the_arduino_default_table_with_its_nvs() -> None:
    from esp32tl.flash import partitions

    table = partitions(platformio_build("arduino_shell").table())
    nvs = table["nvs"]
    assert (nvs.type, nvs.subtype, nvs.offset, nvs.size) == (1, 2, 0x9000, 0x5000)
    # the application at ota_0, where pioarduino flashes it and esp32tl expects it
    assert (table["app0"].subtype, table["app0"].offset) == (0x10, 0x10000)
