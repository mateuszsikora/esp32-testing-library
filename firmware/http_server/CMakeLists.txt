cmake_minimum_required(VERSION 3.16)
# A fixed version, not git describe's: the boot prints it, and a commit hash of another length
# moves the times the tests quote.
set(PROJECT_VER "1")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(http_server)
