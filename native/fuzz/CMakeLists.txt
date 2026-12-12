# native/fuzz -- one libFuzzer target per parser or message format (rule 2).
# Built only by the fuzz preset; each runs as a CTest test named fuzz.<name>.
jarvis_add_fuzzer(spsc_queue_fuzz spsc_queue_fuzz.cpp jarvis_native)
