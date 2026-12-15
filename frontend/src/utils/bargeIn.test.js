import { decideHeard, echoOverlap, judgeHeardWhileSpeaking, reportBargeIn, wordsOf } from './bargeIn';

const policy = { enabled: true, min_words: 2, echo_overlap: 0.6, cooldown_ms: 500, echo_tail_ms: 2500 };
const line = 'Sir, you have three meetings tomorrow. First up is a screening at 8 AM on Microsoft Teams.';

describe('bargeIn', () => {
  test('words ignore case, punctuation and accents', () => {
    expect(wordsOf("Sir, it's 8 AM — café!")).toEqual(['sir', "it's", '8', 'am', 'cafe']);
  });

  test('a fragment of the line being said is its echo', () => {
    expect(echoOverlap('three meetings tomorrow first up', line)).toBe(1);
    expect(judgeHeardWhileSpeaking('a screening at 8 am', [line], policy).verdict).toBe('echo');
  });

  test('the user talking over it is an interruption', () => {
    expect(judgeHeardWhileSpeaking('stop that what about friday', [line], policy).verdict).toBe('user');
    expect(judgeHeardWhileSpeaking('wait open my email instead', [line], policy).verdict).toBe('user');
  });

  test('an interim transcript cut mid-word is still the echo', () => {
    expect(echoOverlap('three meetings tomor', line)).toBe(1);
    expect(echoOverlap('tomor three meetings', line)).toBeLessThan(1); // only the last word may be cut
  });

  test('an echo of a queued line is still an echo', () => {
    const queued = 'Your Vals AI interview is on Google Meet.';
    expect(judgeHeardWhileSpeaking('vals ai interview', [line, queued], policy).verdict).toBe('echo');
  });

  test('too little heard is not judged', () => {
    expect(judgeHeardWhileSpeaking('um', [line], policy).verdict).toBe('undecided');
    expect(judgeHeardWhileSpeaking('', [line], policy).verdict).toBe('undecided');
  });

  test('the operator decides: off, or a stricter threshold', () => {
    expect(judgeHeardWhileSpeaking('stop that now', [line], { ...policy, enabled: false }).verdict)
      .toBe('undecided');
    expect(judgeHeardWhileSpeaking('Sir stop now', [line], { ...policy, echo_overlap: 0.3 }).verdict)
      .toBe('echo');
    expect(judgeHeardWhileSpeaking('stop that what about friday', [line], null).verdict).toBe('undecided');
  });
});

// What the page does with each result (2026-10-15: JARVIS's "Let me check."
// came back after the line ended and was sent as the user's command).
describe('decideHeard', () => {
  const ack = 'Let me check.';
  const moment = (over) => ({ speaking: false, msSinceSpoke: null, msSinceBargeIn: null,
    utteranceJudged: false, ...over });

  test('its own echo, finalised after the line ended, is ignored', () => {
    const heard = decideHeard('let me check your account', [ack, line], policy, moment({ msSinceSpoke: 1200 }));
    expect(heard.action).toBe('ignore');
  });

  test('the user talking over JARVIS interrupts it; right after it, is the user', () => {
    expect(decideHeard('what about friday', [line], policy, moment({ speaking: true })).action)
      .toBe('interrupt');
    expect(decideHeard('what about friday', [line], policy, moment({ msSinceSpoke: 800 })).action)
      .toBe('user');
  });

  test('outside the speech and its echo window, the usual handling applies', () => {
    expect(decideHeard('let me check', [ack], policy, moment({ msSinceSpoke: 9000 })).action).toBe('pass');
    expect(decideHeard('let me check', [ack], policy, moment()).action).toBe('pass');
  });

  test('an utterance is judged once: its later words are the same speaker', () => {
    // "what's 17 times 23" re-interrupted itself at every interim result.
    const later = moment({ speaking: true, utteranceJudged: true });
    expect(decideHeard('three meetings tomorrow', [line], policy, later).action).toBe('pass');
  });

  test('right after an interruption, the cooldown holds', () => {
    const heard = decideHeard('what about friday', [line], policy, moment({ speaking: true, msSinceBargeIn: 100 }));
    expect(heard).toMatchObject({ action: 'ignore', reason: 'cooldown' });
  });

  test('no policy, or a policy switched off, changes nothing', () => {
    expect(decideHeard('stop now', [line], null, moment({ speaking: true })).action).toBe('pass');
    expect(decideHeard('stop now', [line], { ...policy, enabled: false }, moment({ speaking: true })).action)
      .toBe('pass');
  });
});

// JARVIS speaks numbers as words; the recogniser writes what it hears as
// digits (2026-10-15: "from eight thirty to nine AM" came back as
// "8:30 to 9 a.m.", matched 2 words in 6, and JARVIS stopped itself).
describe('one canonical form for what was said and what was heard', () => {
  const said = 'First up is a Babel Audio onboarding session in Google Meet from eight thirty to nine AM.';
  const lunch = 'Then you have lunch with the operator from one to two PM.';

  test('number words become the digits a recogniser writes', () => {
    expect(wordsOf('eight thirty to nine AM')).toEqual(['8', '30', 'to', '9', 'am']);
    expect(wordsOf('from 8:30 to 9 a.m.')).toEqual(['from', '8', '30', 'to', '9', 'am']);
    expect(wordsOf('twenty five')).toEqual(['25']);
    expect(wordsOf('two hundred and five')).toEqual(['205']);
    expect(wordsOf('five twenty')).toEqual(['5', '20']);
    expect(wordsOf('at 3 p.m')).toEqual(['at', '3', 'pm']);
    expect(wordsOf('Dr. Smith')).toEqual(['dr', 'smith']);
    expect(wordsOf('café')).toEqual(['cafe']);
  });

  test('the live echo is recognised as JARVIS, not the user', () => {
    expect(echoOverlap('in google meet from 8:30 to 9 a.m.', said)).toBe(1);
    expect(echoOverlap('lunch with the operator from 1 to 2 p.m.', lunch)).toBe(1);
    const moment = { speaking: true, msSinceSpoke: null, msSinceBargeIn: null, utteranceJudged: false };
    expect(decideHeard('from 8:30 to 9 a.m.', [said, lunch], policy, moment).action).toBe('ignore');
  });

  test('the user still interrupts', () => {
    const moment = { speaking: true, msSinceSpoke: null, msSinceBargeIn: null, utteranceJudged: false };
    expect(decideHeard('what about friday at 3', [said, lunch], policy, moment).action).toBe('interrupt');
  });
});

describe('reportBargeIn', () => {
  test('tells the backend which commands were talked over, once each', async () => {
    const calls = [];
    const fetchImpl = (url, init) => {
      calls.push([url, init]);
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ outcomes: { a: 'stopping' } }) });
    };
    const report = await reportBargeIn('http://jarvis', ['a', 'a', null, '', 'b'], fetchImpl);
    expect(report).toEqual({ outcomes: { a: 'stopping' } });
    expect(calls).toHaveLength(1);
    expect(calls[0][0]).toBe('http://jarvis/audio/barge-in');
    expect(calls[0][1].method).toBe('POST');
    expect(JSON.parse(calls[0][1].body)).toEqual({ requestIds: ['a', 'b'] });
  });

  test('nothing to report sends nothing', async () => {
    const fetchImpl = jest.fn();
    expect(await reportBargeIn('http://jarvis', [], fetchImpl)).toBeNull();
    expect(await reportBargeIn('', ['a'], fetchImpl)).toBeNull();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test('a backend that cannot be reached never breaks the interruption', async () => {
    expect(await reportBargeIn('http://jarvis', ['a'], () => Promise.reject(new Error('down')))).toBeNull();
    expect(await reportBargeIn('http://jarvis', ['a'], () => { throw new Error('sync'); })).toBeNull();
    expect(await reportBargeIn('http://jarvis', ['a'],
      () => Promise.resolve({ ok: false, status: 403 }))).toBeNull();
  });
});
