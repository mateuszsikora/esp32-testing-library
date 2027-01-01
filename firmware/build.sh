#!/bin/sh
# Builds the validation firmware for the classic ESP32 (plan M0), each image
# into $FIRMWARE_OUT/<image>/build/, the layout pytest-embedded's IdfApp reads:
# flasher_args.json, which the backend turns into the runner's --flash-at
# offsets, beside the ELF, the binaries and config/sdkconfig.json.
# FIRMWARE_OUT is firmware/ by default (with --chips too), or examples/ with --examples.
# With --chips it builds the images of the other chips the runner emulates,
# each IMAGE@CHIP into $FIRMWARE_OUT/<image>/build-<chip>/, from the same
# projects, for ESP-IDF target CHIP.
#
#   firmware/build.sh [--shard K/N] [IMAGE...]     all validation images when none is named
#   firmware/build.sh --examples [--shard K/N] [NAME...]     all examples when none is named
#   firmware/build.sh --chips [--chip CHIP,...] [--shard K/N] [IMAGE@CHIP...]     all of them
#       when none is named; --chip keeps those of the chips it names, so that CI can build each
#       ESP-IDF version's images on a runner of their own
#
# The build runs in ESP-IDF's container, pinned by digest: one ESP-IDF version
# per chip (container_of), v5.3.6 for all but the ESP32-C6 and the ESP32-P4
# (v5.5.4) and the ESP32-S31 (v6.1), whose images run in a container of their own. IDF_LOCAL=1 builds
# with the ESP-IDF of the calling shell instead (export.sh sourced), for
# iteration; goldens come from the container build only, because a local IDF
# need not be the pinned one (plan §7). Every build directory records how it
# was built in esp32tl-build.json, with "container": null for a local build.
#
# Builds are incremental. A build directory is removed first when its
# esp32tl-build.json is missing or, compared as text, differs from the
# record of the build about to start: another ESP-IDF version, container or
# project directory. ESP-IDF refuses some of these itself (another project
# directory, Python or toolchain, as a switch between a local and a
# container build brings), but would reuse a directory from a version or
# container that changes none of them and keep the old build's sdkconfig:
# the image would not be what a build from scratch makes.
# esp32tl-built marks a build that finished. flasher_args.json cannot: CMake
# writes it while configuring, before anything is compiled.
set -eu

IDF_VERSION=v5.3.6
CONTAINER=espressif/idf:$IDF_VERSION@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070
# The ESP32-C6 and the ESP32-P4 need ESP-IDF v5.5.x: esp32sim's C6 hooks Bluetooth
# LE only in an image of v5.5.x, v5.3.6's P4 images do not get past the ROM in
# esp32sim, and v5.5.4 is the release esp32sim checks both against.
V55_IDF_VERSION=v5.5.4
V55_CONTAINER=espressif/idf:$V55_IDF_VERSION@sha256:b9f2d6ea1c19e0c9f7959bdb74a9e3c775642f9d0f3b841937c5fa3363db892b
# The ESP32-S31 is a target of ESP-IDF v6.1 on, as a preview.
S31_IDF_VERSION=v6.1
S31_CONTAINER=espressif/idf:$S31_IDF_VERSION@sha256:81893c71bb5e570088901f21def8684c25cd2a9020281bd01b843a7655edb18c
# bt_spp_ota_v2 last, four places after bt_spp_ota: CI's four idf shards then build both in one.
IMAGES="hello_world console_repl nmea_reader gpio_echo sdspi sd_remount modem_at modem_recovery nvs_reader pppos_client mqtt_session http_request http_server websocket_client softap_fallback persistence ota_state timer_wake reset_reasons rtc_watchdog i2c_devices deep_sleep bt_spp_initiator bt_spp_ota bt_spp_initiator_psram hello_world_8mb uart_rate_switch bt_spp_ota_v2"
# The images of the other chips: what their tests in tests/test_chips.py run.
CHIP_IMAGES=
for chip in esp32s3 esp32c3 esp32c6; do
	for image in hello_world console_repl gpio_echo nmea_reader nvs_reader http_request; do
		CHIP_IMAGES="${CHIP_IMAGES:+$CHIP_IMAGES }$image@$chip"
	done
done
CHIP_IMAGES="$CHIP_IMAGES hello_world_psram@esp32s3"
# A SoftAP, which the harness's virtual station joins (wifi.station).
for chip in esp32s3 esp32c3 esp32c6; do
	CHIP_IMAGES="$CHIP_IMAGES softap@$chip"
done
# A SoftAP beside a station, for both virtual roles in one test.
for chip in esp32s3 esp32c3 esp32c6; do
	CHIP_IMAGES="$CHIP_IMAGES softap_fallback@$chip"
done
# Bluetooth LE: ESP-IDF's Bluedroid GATT examples, which the LE peers of tests/test_ble.py drive.
for chip in esp32s3 esp32c3 esp32c6; do
	for image in gatt_server gatt_client gatt_security_server; do
		CHIP_IMAGES="$CHIP_IMAGES $image@$chip"
	done
done
CHIP_IMAGES="$CHIP_IMAGES hello_world_8mb@esp32s3 hello_world_8mb@esp32c3 hello_world_8mb@esp32c6"
# The console on USB-Serial/JTAG, which the classic ESP32 does not have.
CHIP_IMAGES="$CHIP_IMAGES console_repl_usb@esp32s3 console_repl_usb@esp32c3 console_repl_usb@esp32c6"
# The ESP32-P4 and the ESP32-S31: what esp32sim models of them. hello_world_rev1
# is the P4's hello_world for chip revisions below v3.0.
for chip in esp32p4 esp32s31; do
	for image in hello_world console_repl console_repl_usb gpio_echo nvs_reader hello_world_psram; do
		CHIP_IMAGES="$CHIP_IMAGES $image@$chip"
	done
done
CHIP_IMAGES="$CHIP_IMAGES hello_world_rev1@esp32p4"
# Each boot's reset reason as ESP-IDF names it, on every chip.
for chip in esp32s3 esp32c3 esp32c6 esp32p4 esp32s31; do
	CHIP_IMAGES="$CHIP_IMAGES reset_reasons@$chip"
done
# Deep sleep and its timer wake, on the chips whose deep sleep esp32sim models.
for chip in esp32s3 esp32c3 esp32c6; do
	CHIP_IMAGES="$CHIP_IMAGES timer_wake@$chip"
done
# The board's I2C devices, on the chips whose I2C controllers esp32sim matches devices to by pins.
for chip in esp32s3 esp32c3 esp32c6; do
	CHIP_IMAGES="$CHIP_IMAGES i2c_devices@$chip"
done
# ESP-IDF's sdspi example, unmodified, whose reads go through GP-SPI RX DMA, on the chips whose
# GP-SPI esp32sim gives the board's pins.
for chip in esp32s3 esp32c3 esp32c6; do
	CHIP_IMAGES="$CHIP_IMAGES sdspi@$chip"
done
# An RGB panel on the LCD_CAM, whose frames esp32sim gives the board on the ESP32-S3 only, with its
# frame buffers in internal RAM, in PSRAM, and, at 800 x 480, in PSRAM behind bounce buffers.
CHIP_IMAGES="$CHIP_IMAGES rgb_panel@esp32s3 rgb_panel_psram@esp32s3 rgb_panel_bounce@esp32s3"
# The ESP32-S31's flash read while the firmware runs: its esp32sim model keeps what the firmware
# writes in its cache until a reset.
CHIP_IMAGES="$CHIP_IMAGES persistence@esp32s31"
family=firmware
if [ "${1:-}" = --chips ]; then
	shift
	family=chips
	IMAGES=$CHIP_IMAGES
	if [ "${1:-}" = --chip ]; then
		[ $# -ge 2 ] || { echo "firmware/build.sh: --chip needs CHIP,..." >&2; exit 1; }
		IMAGES=
		for entry in $CHIP_IMAGES; do
			case ",$2," in
			*",${entry#*@},"*) IMAGES="${IMAGES:+$IMAGES }$entry" ;;
			esac
		done
		[ -n "$IMAGES" ] || { echo "firmware/build.sh: --chip $2: no images for these chips" >&2; exit 1; }
		shift 2
	fi
elif [ "${1:-}" = --examples ]; then
	shift
	family=examples
	IMAGES=
	for project in "$(dirname "$0")"/../examples/*/CMakeLists.txt; do
		[ -f "$project" ] || continue
		name=${project%/CMakeLists.txt}
		IMAGES="${IMAGES:+$IMAGES }${name##*/}"
	done
	[ -n "$IMAGES" ] || { echo "firmware/build.sh: no examples found" >&2; exit 1; }
fi

die() {
	echo "firmware/build.sh: $*" >&2
	exit 1
}

# The container, and so the ESP-IDF version, that builds for the target $1.
container_of() {
	case $1 in
	esp32c6 | esp32p4) echo "$V55_CONTAINER" ;;
	esp32s31) echo "$S31_CONTAINER" ;;
	*) echo "$CONTAINER" ;;
	esac
}

# The ESP-IDF target of an entry: CHIP of IMAGE@CHIP, the classic ESP32 otherwise.
target_of() {
	case $1 in
	*@*) echo "${1#*@}" ;;
	*) echo esp32 ;;
	esac
}

# The ESP-IDF project an image is built from: one of ESP-IDF's examples, or
# one kept under firmware/ or examples/ (the working directory is the repository's root
# when this runs).
project_of() {
	if [ "$family" = examples ]; then
		echo "$PWD/examples/$1"
		return
	fi
	case $1 in
	hello_world | hello_world_psram | hello_world_8mb | hello_world_rev1)
		echo "$IDF_PATH/examples/get-started/hello_world"
		;;
	deep_sleep) echo "$IDF_PATH/examples/system/deep_sleep" ;;
	gatt_server | gatt_client | gatt_security_server)
		echo "$IDF_PATH/examples/bluetooth/bluedroid/ble/$1"
		;;
	bt_spp_initiator | bt_spp_initiator_psram)
		echo "$IDF_PATH/examples/bluetooth/bluedroid/classic_bt/bt_spp_initiator"
		;;
	http_request | sdspi)
		# Copied, unchanged, into the output: their component manager writes
		# dependencies.lock into the project (sdspi's from ESP-IDF v5.5 on), and
		# ESP-IDF's own examples are read-only in the container. One copy per
		# ESP-IDF version, made once.
		case $1 in
		http_request) example=protocols/http_request ;;
		sdspi) example=storage/sd_card/sdspi ;;
		esac
		# make -j builds an image for several chips at once, each in a container of its own
		# whose PIDs start anew, and each may be the first to need the copy: each copies into a
		# directory mktemp makes unique and renames it into place. rename(2) of a directory is
		# atomic and refuses a target that exists, which mv then takes for a directory to move
		# into: a copy that lost the race is removed from there.
		source=$out/.$1-$idf_version
		if [ ! -d "$source" ]; then
			partial=$(mktemp -d "$source.partial.XXXXXX")
			cp -Rp "$IDF_PATH/examples/$example/." "$partial"
			mv "$partial" "$source"
			rm -rf "$partial" "$source/${partial##*/}"
		fi
		echo "$source"
		;;
	console_repl) echo "$PWD/firmware/console_repl" ;;
	console_repl_usb) echo "$PWD/firmware/console_repl_usb" ;;
	nmea_reader) echo "$PWD/firmware/nmea_reader" ;;
	gpio_echo) echo "$PWD/firmware/gpio_echo" ;;
	modem_at) echo "$PWD/firmware/modem_at" ;;
	modem_recovery) echo "$PWD/firmware/modem_recovery" ;;
	pppos_client) python3 firmware/pppos_client/prepare.py "$out" ;;
	mqtt_session) echo "$PWD/firmware/mqtt_session" ;;
	nvs_reader) echo "$PWD/firmware/nvs_reader" ;;
	persistence) echo "$PWD/firmware/persistence" ;;
	ota_state) echo "$PWD/firmware/ota_state" ;;
	bt_spp_ota | bt_spp_ota_v2) echo "$PWD/firmware/bt_spp_ota" ;;
	timer_wake) echo "$PWD/firmware/timer_wake" ;;
	reset_reasons) echo "$PWD/firmware/reset_reasons" ;;
	rtc_watchdog) echo "$PWD/firmware/rtc_watchdog" ;;
	i2c_devices) echo "$PWD/firmware/i2c_devices" ;;
	rgb_panel | rgb_panel_psram | rgb_panel_bounce) echo "$PWD/firmware/rgb_panel" ;;
	sd_remount) echo "$PWD/firmware/sd_remount" ;;
	http_server) echo "$PWD/firmware/http_server" ;;
	websocket_client) echo "$PWD/firmware/websocket_client" ;;
	uart_rate_switch) echo "$PWD/firmware/uart_rate_switch" ;;
	softap) echo "$PWD/firmware/softap" ;;
	softap_fallback) echo "$PWD/firmware/softap_fallback" ;;
	esac
}

# CI can split a family without maintaining another copy of its image list.
shard=1
shards=1
if [ "${1:-}" = --shard ]; then
	[ $# -ge 2 ] || die "--shard needs K/N"
	case $2 in
	*[!0-9/]* | */*/* | /* | */ | '') die "--shard needs K/N" ;;
	esac
	shard=${2%/*}
	shards=${2#*/}
	case $shard:$shards in 0* | *:0*) die "--shard needs positive integers without leading zeros" ;; esac
	[ "$shard/$shards" = "$2" ] && [ "$shard" -ge 1 ] &&
		[ "$shards" -ge "$shard" ] || die "--shard needs 1 <= K <= N"
	shift 2
fi

for image in "$@"; do
	case " $IMAGES " in
	*" $image "*) ;;
	*) die "unknown image '$image'; the images are: $IMAGES" ;;
	esac
done
# Intentional splitting: image names contain neither whitespace nor glob characters.
# shellcheck disable=SC2086
[ $# -gt 0 ] || set -- $IMAGES

selected=
index=0
for image in "$@"; do
	if [ "$((index % shards + 1))" -eq "$shard" ]; then
		selected="$selected $image"
	fi
	index=$((index + 1))
done
[ -n "$selected" ] || die "shard $shard/$shards selects no images"
# shellcheck disable=SC2086
set -- $selected

# What the build needs is checked before anything is written. Docker creates
# /.dockerenv in every container; without it, ESP32TL_CONTAINER was left set on
# the host, and a build that took it for the container's would record a
# container it never ran in.
if [ -n "${ESP32TL_CONTAINER:-}" ]; then
	[ -f /.dockerenv ] || die "ESP32TL_CONTAINER is set outside a container; unset it"
	container="\"$ESP32TL_CONTAINER\""
elif [ "${IDF_LOCAL:-}" = 1 ]; then
	command -v idf.py >/dev/null 2>&1 && [ -n "${IDF_PATH:-}" ] ||
		die "IDF_LOCAL=1 needs ESP-IDF in the environment: source \$IDF_PATH/export.sh first"
	container=null
else
	command -v docker >/dev/null 2>&1 ||
		die "needs Docker, or IDF_LOCAL=1 to build with a local ESP-IDF"
	docker info >/dev/null 2>&1 ||
		die "the Docker daemon is not reachable ('docker info' failed); is Docker running?"
	container=
fi

# Before changing directory, so that a relative FIRMWARE_OUT is the caller's.
# The images of the other chips go beside the classic chip's, in firmware/.
tree=firmware
[ "$family" != examples ] || tree=examples
out=${FIRMWARE_OUT:-$(dirname "$0")/../$tree}
mkdir -p "$out"
out=$(cd "$out" && pwd -P)
cd "$(dirname "$0")/.."

# The host side: start the containers, one for each ESP-IDF version the images
# need, in the order the images first need them, each of which runs this
# script again with ESP32TL_CONTAINER naming its image and ESP32TL_HOST_OUT the
# host's path of /out, for the messages.
if [ -z "$container" ]; then
	images=$*
	containers=
	for entry in $images; do
		image_container=$(container_of "$(target_of "$entry")")
		case " $containers " in
		*" $image_container "*) ;;
		*) containers="$containers $image_container" ;;
		esac
	done
	for image_container in $containers; do
		set --
		for entry in $images; do
			[ "$(container_of "$(target_of "$entry")")" != "$image_container" ] ||
				set -- "$@" "$entry"
		done
		case $family in
		examples) set -- --examples "$@" ;;
		chips) set -- --chips "$@" ;;
		esac
	# The repository read-only, so a build cannot write into it except
	# through /out. hello_world writes nothing into its project directory; a
	# project under firmware/ that takes components from the component manager
	# writes dependencies.lock and managed_components/ into its own, and needs
	# that directory writable first. The host's uid owns what the build
	# writes; HOME=/tmp gives that uid, unknown to the image, a writable home.
	# The image turns ccache on, and the container shares its cache between
	# images, but every compile line and working directory names the image's
	# build directory: CCACHE_BASEDIR and CCACHE_NOHASHDIR leave those out of
	# the hash, or no image would hit what another compiled.
		docker run --rm --init \
			--user "$(id -u):$(id -g)" \
			--env HOME=/tmp \
			--env CCACHE_BASEDIR=/out \
			--env CCACHE_NOHASHDIR=1 \
			--env ESP32TL_CONTAINER="$image_container" \
			--env FIRMWARE_OUT=/out \
			--env ESP32TL_HOST_OUT="$out" \
			--volume "$PWD:/project:ro" \
			--volume "$out:/out" \
			--workdir /project \
			"$image_container" firmware/build.sh "$@" || exit
	done
	exit 0
fi

idf_version=$(idf.py --version | sed -n 's/^ESP-IDF //p')
[ -n "$idf_version" ] || die "'idf.py --version' printed no ESP-IDF version"
if [ "$container" = null ]; then
	echo "firmware/build.sh: IDF_LOCAL=1, ESP-IDF $idf_version at $IDF_PATH; not for goldens, which come from the containers ($IDF_VERSION; $V55_IDF_VERSION for the ESP32-C6 and the ESP32-P4, $S31_IDF_VERSION for the ESP32-S31)" >&2
fi

json_string() {
	printf '"%s"' "$(printf '%s' "$1" | sed 's/[\\"]/\\&/g')"
}

# bt_spp_ota_v2 flashes bt_spp_ota's image, from beside its own build directory: bt_spp_ota is
# built first, moved before it when named after it, and added when it is not there,
# as in a shard of CI's that has bt_spp_ota_v2 without it.
case " $* " in
*" bt_spp_ota_v2 "*)
	case " $* " in
	*" bt_spp_ota "*)
		reordered=
		moved=
		for image in "$@"; do
			case $image:$moved in
			bt_spp_ota:1) ;;
			bt_spp_ota:*) moved=0 reordered="$reordered $image" ;;
			bt_spp_ota_v2:) moved=1 reordered="$reordered bt_spp_ota $image" ;;
			*) reordered="$reordered $image" ;;
			esac
		done
		# shellcheck disable=SC2086
		set -- $reordered
		;;
	*) [ -f "$out/bt_spp_ota/build/esp32tl-built" ] || set -- bt_spp_ota "$@" ;;
	esac
	;;
esac

for entry in "$@"; do
	# IMAGE@CHIP for --chips, IMAGE otherwise; the build directory names a chip other than the
	# classic ESP32.
	image=${entry%@*}
	target=esp32
	dir=build
	if [ "$entry" != "$image" ]; then
		target=${entry#*@}
		dir=build-$target
	fi
	# An image runs in its chip's container only: what it records is how it was built.
	if [ "$container" != null ] && [ "$container" != "\"$(container_of "$target")\"" ]; then
		die "$entry is built in $(container_of "$target"), not in $ESP32TL_CONTAINER"
	fi
	project=$(project_of "$image")
	build=$out/$image/$dir
	shown=${ESP32TL_HOST_OUT:-$out}/$image/$dir
	provenance=$(printf '{"idf_version": %s, "container": %s, "project": %s, "target": %s}' \
		"$(json_string "$idf_version")" "$container" "$(json_string "$project")" \
		"$(json_string "$target")")
	if [ -d "$build" ] && [ "$(cat "$build/esp32tl-build.json" 2>/dev/null)" != "$provenance" ]; then
		echo "firmware/build.sh: $image: $shown was built another way, removing it"
		rm -rf "$build"
	fi
	mkdir -p "$build"
	rm -f "$build/esp32tl-built"
	printf '%s\n' "$provenance" >"$build/esp32tl-build.json"
	# sdkconfig in the build directory: the project directory may be ESP-IDF's
	# own examples, or read-only.
	# An image that adds options of its own to its project's keeps them in
	# firmware/<image>/sdkconfig.defaults, read after the project's; ESP-IDF's
	# hello_world has none of its own.
	case $family:$image in
	firmware:pppos_client | firmware:bt_spp_initiator_psram | firmware:bt_spp_ota_v2)
		defaults="$project/sdkconfig.defaults;$PWD/firmware/$image/sdkconfig.defaults"
		;;
	chips:hello_world_psram | *:hello_world_8mb | chips:hello_world_rev1 | chips:rgb_panel_psram | chips:rgb_panel_bounce)
		defaults=$PWD/firmware/$image/sdkconfig.defaults
		;;
	*) defaults= ;;
	esac
	# ESP-IDF reads the defaults only into a new sdkconfig: one the build directory kept from
	# before a defaults file changed would keep the options as they were, an option the source
	# now needs off. A defaults file newer than it, the project's own when none are named, and
	# its .<target> variant, has it written anew.
	if [ -f "$build/sdkconfig" ]; then
		stale=
		rest="${defaults:-$project/sdkconfig.defaults};"
		while [ -n "$rest" ]; do
			file=${rest%%;*}
			rest=${rest#*;}
			for each in "$file" "$file.$target"; do
				if [ -f "$each" ] && [ "$each" -nt "$build/sdkconfig" ]; then
					stale=$each
				fi
			done
		done
		if [ -n "$stale" ]; then
			echo "firmware/build.sh: $image: $stale is newer than $shown/sdkconfig, writing it anew"
			rm -f "$build/sdkconfig"
		fi
	fi
	# ESP-IDF v6.1 builds for the ESP32-S31 as a preview target only.
	set --
	[ "$target" != esp32s31 ] || set -- --preview
	set -- "$@" -C "$project" -B "$build" -DSDKCONFIG="$build/sdkconfig" -DIDF_TARGET="$target"
	# ESP-IDF reads <file>.<target> after each file of SDKCONFIG_DEFAULTS, when there is one.
	[ -z "$defaults" ] || set -- "$@" "-DSDKCONFIG_DEFAULTS=$defaults"
	# From ESP-IDF v5.5 on, hello_world builds only main and what it requires
	# (MINIMAL_BUILD), which leaves the PSRAM driver, and CONFIG_SPIRAM with it,
	# out: the PSRAM image names it.
	case $image:$target in
	hello_world_psram:esp32p4 | hello_world_psram:esp32s31) set -- "$@" "-DCOMPONENTS=main;esp_psram" ;;
	esac
	idf.py "$@" build
	[ -f "$build/flasher_args.json" ] || die "$image: the build wrote no flasher_args.json"
	: >"$build/esp32tl-built"
	echo "firmware/build.sh: $entry built in $shown (ESP-IDF $idf_version)"
done
