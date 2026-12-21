cmake_minimum_required(VERSION 3.15)
project(rocos_test LANGUAGES CXX)
find_package(Git REQUIRED)
if(NOT DEFINED ROCOS_APP)
    find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
    execute_process(COMMAND "${Python3_EXECUTABLE}" -m rocos_test.environment
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
        OUTPUT_VARIABLE resolved_app OUTPUT_STRIP_TRAILING_WHITESPACE RESULT_VARIABLE status)
    if(NOT status EQUAL 0)
        message(FATAL_ERROR "Cannot resolve App checkout. Install PyYAML or use -DROCOS_APP=/path/to/v3")
    endif()
    set(ROCOS_APP "${resolved_app}" CACHE PATH "ROCOS App v3 checkout")
endif()
execute_process(COMMAND "${GIT_EXECUTABLE}" -C "${ROCOS_APP}" branch --show-current
    OUTPUT_VARIABLE app_branch OUTPUT_STRIP_TRAILING_WHITESPACE RESULT_VARIABLE status)
if(NOT EXISTS "${ROCOS_APP}/.git" OR NOT status EQUAL 0 OR NOT app_branch STREQUAL "v3")
    message(FATAL_ERROR "Expected App branch v3 at ${ROCOS_APP}. Check -DROCOS_APP and CMakeCache.txt")
endif()
find_package(Threads REQUIRED)
add_executable(shm_recorder native/shm_recorder.cpp)
target_compile_features(shm_recorder PRIVATE cxx_std_17)
target_include_directories(shm_recorder PRIVATE
    "${ROCOS_APP}/3rdparty/rocos-shm/include" "${ROCOS_APP}/3rdparty/json")
target_link_libraries(shm_recorder PRIVATE Threads::Threads)
