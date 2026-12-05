cmake_minimum_required(VERSION 3.16)
# The build each board reports (BUILD lines, and in its reports to the hub):
# the git commit ("-dirty" with uncommitted changes; a release tag v1.2 in front
# when there is one, never a branch-backup tag: the board keeps 31 characters).
# Re-read when HEAD or the index changes, so a rebuild after a commit says the new one.
if(NOT DEFINED PROJECT_VER)
    execute_process(COMMAND git describe --always --dirty --abbrev=8 --match "v[0-9]*"
                    WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
                    OUTPUT_VARIABLE PROJECT_VER OUTPUT_STRIP_TRAILING_WHITESPACE
                    RESULT_VARIABLE git_rc ERROR_QUIET)
    if(NOT git_rc EQUAL 0 OR PROJECT_VER STREQUAL "")
        set(PROJECT_VER "unknown")
    endif()
    execute_process(COMMAND git rev-parse --git-dir WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
                    OUTPUT_VARIABLE git_dir OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    if(git_dir)
        get_filename_component(git_dir "${git_dir}" ABSOLUTE BASE_DIR ${CMAKE_CURRENT_SOURCE_DIR})
        foreach(f HEAD index)
            if(EXISTS "${git_dir}/${f}")
                set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${git_dir}/${f}")
            endif()
        endforeach()
    endif()
endif()
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(ackwave)
