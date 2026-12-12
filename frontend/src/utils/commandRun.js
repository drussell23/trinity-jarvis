/**
 * commandRun - a command JARVIS is running on this Mac, as the page shows it.
 *
 * The backend runs commands headless (backend/core/headless_command) and
 * reports each one as it goes: `command_started`, `command_approval`,
 * `command_output` (whole lines, already cleaned and redacted) and
 * `command_finished`; a run that needs approval also gets
 * `command_approval_prompt` (backend/core/voice_approval: what is asked, the
 * code to say back, and how it ended). This folds those events into the state of the panel:
 * one run at a time -- a new run replaces the last one shown.
 */

export const COMMAND_EVENTS = Object.freeze([
  'command_started', 'command_approval', 'command_approval_prompt', 'command_output', 'command_finished',
]);

/** How much output the panel keeps (its tail): the backend keeps the whole of it for the answer. */
export const DEFAULT_MAX_CHARS = 20000;

export function isCommandEvent(message) {
  return Boolean(message) && COMMAND_EVENTS.includes(message.type);
}

/**
 * The panel's state after *event*. *state* is null before any run. Events of
 * a run other than the one shown are ignored, except a new start.
 */
export function reduceCommandRun(state, event, maxChars = DEFAULT_MAX_CHARS) {
  if (!isCommandEvent(event)) return state;
  if (event.type === 'command_started') {
    return {
      runId: event.run_id,
      command: event.command || '',
      tier: event.tier || '',
      cwd: event.cwd || '',
      approval: event.needs_approval ? 'needed' : null,
      output: '',
      ended: null,
      exitCode: null,
      reason: '',
    };
  }
  if (event.type === 'command_approval_prompt') {
    // The approval belongs to the run waiting for it (it carries no run id).
    if (!state || state.ended) return state;
  } else if (!state || state.runId !== event.run_id) {
    // A run refused before it started still deserves to be shown.
    if (event.type === 'command_finished' && event.run_id) {
      return {
        runId: event.run_id, command: event.command || '', tier: '', cwd: '', approval: null,
        output: '', ended: event.ended || 'finished', exitCode: event.exit_code ?? null,
        reason: event.reason || '',
      };
    }
    return state;
  }
  if (event.type === 'command_approval') {
    return { ...state, approval: event.state || state.approval };
  }
  if (event.type === 'command_approval_prompt') {
    return {
      ...state,
      prompt: {
        state: event.state || 'waiting',
        summary: event.summary || '',
        code: event.state === 'waiting' ? (event.code || '') : '',
        channel: event.channel || '',
        attemptsLeft: event.attempts_left ?? null,
      },
    };
  }
  if (event.type === 'command_output') {
    const text = String(event.text || '');
    const prefix = event.stream === 'stderr' ? text.replace(/^(?=.)/gm, '! ') : text;
    const output = (state.output + prefix).slice(-maxChars);
    return { ...state, output };
  }
  return {
    ...state,
    ended: event.ended || 'finished',
    exitCode: event.exit_code ?? null,
    reason: event.reason || '',
  };
}

/** One line describing where the run stands. */
export function commandStatus(state) {
  if (!state) return '';
  if (!state.ended) {
    if (state.prompt && state.prompt.state === 'waiting' && state.prompt.code) {
      return `Say the code ${state.prompt.code.split('').join(' ')} to approve, or "cancel"`;
    }
    if (state.approval === 'waiting' || state.approval === 'needed') return 'Waiting for your approval';
    return 'Running';
  }
  if (state.ended === 'finished') return state.exitCode === 0 ? 'Finished' : `Exited with status ${state.exitCode}`;
  return state.reason || state.ended;
}
