//  Every suite of this bundle is nested in `OneAtATime`, so one test runs at
//  a time.
//
//  These are tests of real-time audio, and several of them read the Mac's own
//  speech synthesizer. Beside each other they were not reliable, for one
//  measured reason: Swift runs tests on a shared pool with a thread to a core,
//  and a parallel run keeps every thread of it busy through its first seconds
//  (sampled: all eight, one of them held four seconds by a single CoreAudio
//  call).
//
//    - `AVSpeechSynthesizer.write` hands a line's word marks over through
//      that same pool, and drops them when no thread comes free before the
//      line has finished. macOS 27.3.1, eight cores: eight busy tasks cost
//      every line its marks (10 lines of 10, the audio all there, the marks
//      never delivered later), seven cost none. The tests that read Daniel's
//      words lost them in 5 full runs of 10.
//    - The tests that bound a wait in milliseconds (a stop within 5 ms) were
//      measured while eight other tests computed.
//
//  One at a time, the pool is as idle as the daemon's own. A new suite goes
//  inside an `extension OneAtATime { }` like the rest.

import Testing

@Suite(.serialized) enum OneAtATime {}
