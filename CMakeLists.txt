cmake_minimum_required(VERSION 3.15)
project(rocos_test LANGUAGES CXX)
set(ROCOS_APP "${CMAKE_CURRENT_SOURCE_DIR}/../rocos-app-v3" CACHE PATH "ROCOS App v3 checkout")
find_package(Threads REQUIRED)
add_executable(shm_recorder native/shm_recorder.cpp)
target_compile_features(shm_recorder PRIVATE cxx_std_17)
target_include_directories(shm_recorder PRIVATE
    "${ROCOS_APP}/3rdparty/rocos-shm/include" "${ROCOS_APP}/3rdparty/json")
target_link_libraries(shm_recorder PRIVATE Threads::Threads)
