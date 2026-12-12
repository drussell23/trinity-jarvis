# native/tests -- one CTest executable per suite; each calls jarvis_guardrails,
# so the tests build under the same warnings, hardening and sanitizer as the code.
foreach(suite IN ITEMS ffi_test spsc_queue_test qos_test)
    add_executable(${suite} ${suite}.cpp)
    jarvis_guardrails(${suite})
    target_link_libraries(${suite} PRIVATE jarvis_native jarvis_ffi)
    add_test(NAME ${suite} COMMAND ${suite})
endforeach()
