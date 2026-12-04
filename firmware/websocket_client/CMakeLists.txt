cmake_minimum_required(VERSION 3.19)
# esp_websocket_client from the esp-protocols archive that pppos_client's checksum-verifying script
# fetches (its revision and SHA-256 pinned there) into the writable build tree, checked to be the
# version the tests were written against.
find_package(Python3 REQUIRED COMPONENTS Interpreter)
file(MAKE_DIRECTORY "${CMAKE_BINARY_DIR}/dependencies")
execute_process(
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_LIST_DIR}/../pppos_client/prepare.py"
            "${CMAKE_BINARY_DIR}/dependencies"
    OUTPUT_VARIABLE PPPOS_PROJECT OUTPUT_STRIP_TRAILING_WHITESPACE
    COMMAND_ERROR_IS_FATAL ANY)
# components/esp_modem/examples/pppos_client, three levels below components/.
get_filename_component(WEBSOCKET_COMPONENT "${PPPOS_PROJECT}/../../../esp_websocket_client" ABSOLUTE)
file(STRINGS "${WEBSOCKET_COMPONENT}/idf_component.yml" WEBSOCKET_VERSION REGEX "^version: ")
if(NOT WEBSOCKET_VERSION STREQUAL "version: \"1.4.0\"")
    message(FATAL_ERROR "esp_websocket_client is ${WEBSOCKET_VERSION}, not 1.4.0")
endif()
set(EXTRA_COMPONENT_DIRS "${WEBSOCKET_COMPONENT}")
# All components are supplied above or by ESP-IDF; no registry resolution is needed.
set(ENV{IDF_COMPONENT_MANAGER} "0")
# A fixed version, not git describe's: the boot prints it, and a commit hash of another length
# moves the times the tests quote.
set(PROJECT_VER "1")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(websocket_client)
