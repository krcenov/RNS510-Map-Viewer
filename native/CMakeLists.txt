cmake_minimum_required(VERSION 3.16)
project(rns510core C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

add_library(rns510core SHARED src/rns510core.cpp src/rns510db.cpp src/rns510route.cpp src/rns510inflate.cpp src/rns510tiles.cpp
  third_party/sqlite/sqlite3.c
  third_party/zlib/adler32.c third_party/zlib/crc32.c third_party/zlib/inffast.c
  third_party/zlib/inflate.c third_party/zlib/inftrees.c third_party/zlib/zutil.c)
# firmware menu drawing
target_sources(rns510core PRIVATE src/rns510render.cpp)
set_source_files_properties(third_party/sqlite/sqlite3.c PROPERTIES COMPILE_DEFINITIONS
  "SQLITE_THREADSAFE=1;SQLITE_DEFAULT_MEMSTATUS=0;SQLITE_OMIT_LOAD_EXTENSION;SQLITE_OMIT_DEPRECATED;SQLITE_DQS=0")
# area road naming and map drawing loops
target_sources(rns510core PRIVATE src/rns510draw.cpp)
# POI coordinates, house numbers and street names loaded after the disc opens
target_sources(rns510core PRIVATE src/rns510loads.cpp)
# drawing tiles
target_sources(rns510core PRIVATE src/rns510tiles_draw.cpp)
target_include_directories(rns510core PRIVATE src third_party/sqlite third_party/zlib)
target_compile_definitions(rns510core PRIVATE RNS510CORE_BUILD)
if(MSVC)
  target_compile_options(rns510core PRIVATE /O2 /utf-8 $<$<COMPILE_LANGUAGE:CXX>:/W3 /EHsc>)
  set_source_files_properties(third_party/sqlite/sqlite3.c third_party/zlib/adler32.c third_party/zlib/crc32.c
    third_party/zlib/inffast.c third_party/zlib/inflate.c third_party/zlib/inftrees.c third_party/zlib/zutil.c
    PROPERTIES COMPILE_OPTIONS "/W0")
else()
  target_compile_options(rns510core PRIVATE -O2 -Wall)
  set_target_properties(rns510core PROPERTIES PREFIX "lib")
endif()
