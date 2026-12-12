import { commandStatus, isCommandEvent, reduceCommandRun } from './commandRun';

const start = { type: 'command_started', run_id: 'r1', command: 'system_profiler SPDisplaysDataType', tier: 'yellow', cwd: '/Users/me', needs_approval: false };

describe('commandRun', () => {
  test('a run is shown from its start to its end', () => {
    let s = reduceCommandRun(null, start);
    expect(commandStatus(s)).toBe('Running');
    s = reduceCommandRun(s, { type: 'command_output', run_id: 'r1', stream: 'stdout', text: 'Chipset Model: Apple M1\n' });
    s = reduceCommandRun(s, { type: 'command_output', run_id: 'r1', stream: 'stderr', text: 'warning one\nwarning two\n' });
    s = reduceCommandRun(s, { type: 'command_finished', run_id: 'r1', ended: 'finished', exit_code: 0 });
    expect(s.output).toBe('Chipset Model: Apple M1\n! warning one\n! warning two\n');
    expect(commandStatus(s)).toBe('Finished');
    expect(s.command).toBe('system_profiler SPDisplaysDataType');
  });

  test('approval is shown while it is awaited, and the outcome after', () => {
    let s = reduceCommandRun(null, { ...start, needs_approval: true });
    expect(commandStatus(s)).toBe('Waiting for your approval');
    s = reduceCommandRun(s, { type: 'command_approval', run_id: 'r1', state: 'declined' });
    s = reduceCommandRun(s, { type: 'command_finished', run_id: 'r1', ended: 'declined', reason: "I didn't run that command" });
    expect(s.approval).toBe('declined');
    expect(commandStatus(s)).toBe("I didn't run that command");
  });

  test('a voice approval shows the code while it waits, and never after', () => {
    let s = reduceCommandRun(null, { ...start, needs_approval: true });
    s = reduceCommandRun(s, { type: 'command_approval', run_id: 'r1', state: 'waiting' });
    s = reduceCommandRun(s, { type: 'command_approval_prompt', request_id: 'q', state: 'waiting', code: '4721', summary: 'run rm -rf x', channel: 'voice', attempts_left: 2 });
    expect(commandStatus(s)).toBe('Say the code 4 7 2 1 to approve, or "cancel"');
    s = reduceCommandRun(s, { type: 'command_approval_prompt', request_id: 'q', state: 'approved', summary: 'run rm -rf x' });
    expect(s.prompt.code).toBe('');
    s = reduceCommandRun(s, { type: 'command_approval', run_id: 'r1', state: 'approved' });   // then the gate says so
    expect(commandStatus(s)).toBe('Running');
    const done = reduceCommandRun(s, { type: 'command_finished', run_id: 'r1', ended: 'finished', exit_code: 0 });
    expect(reduceCommandRun(done, { type: 'command_approval_prompt', state: 'waiting', code: '1' })).toBe(done);
    expect(reduceCommandRun(null, { type: 'command_approval_prompt', state: 'waiting', code: '1' })).toBe(null);
  });

  test('a refusal before anything started is shown too', () => {
    const s = reduceCommandRun(null, { type: 'command_finished', run_id: 'r9', command: 'echo $(x)', ended: 'refused', reason: 'not supported' });
    expect(s.ended).toBe('refused');
    expect(commandStatus(s)).toBe('not supported');
  });

  test('events of another run are ignored, a new run replaces the old one', () => {
    let s = reduceCommandRun(null, start);
    s = reduceCommandRun(s, { type: 'command_output', run_id: 'other', stream: 'stdout', text: 'x\n' });
    expect(s.output).toBe('');
    s = reduceCommandRun(s, { ...start, run_id: 'r2', command: 'uptime' });
    expect(s.runId).toBe('r2');
    expect(s.output).toBe('');
  });

  test('the panel keeps the tail of a long output', () => {
    let s = reduceCommandRun(null, start);
    s = reduceCommandRun(s, { type: 'command_output', run_id: 'r1', stream: 'stdout', text: 'a'.repeat(50) + 'END' }, 10);
    expect(s.output).toBe('aaaaaaaEND');
  });

  test('other messages leave the state alone', () => {
    expect(isCommandEvent({ type: 'voice_line' })).toBe(false);
    expect(reduceCommandRun('kept', { type: 'voice_line' })).toBe('kept');
    expect(commandStatus(null)).toBe('');
  });
});
