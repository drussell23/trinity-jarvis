/**
 * voiceSurface - whose ear and mouth this page's room has.
 *
 * A voice surface is a microphone and a speaker used together. When this page
 * is open on the machine JARVIS runs on, that machine's own surface (the Mac
 * audio daemon) is already listening and speaking in the same room: a second
 * ear here heard every sentence twice, got a second answer, and took the
 * daemon's voice for the user (2026-11-11). The backend decides
 * (backend/core/voice_surface) and tells the page with a `voice_surface`
 * message; this module holds that answer and applies it:
 *
 *   owner 'host'   -- the page is the room's display: it shows the turns the
 *                     host takes (`voice_turn`), sends typed commands, and
 *                     neither listens nor speaks.
 *   owner 'client' -- the page is its own room (another device, or a host
 *                     with no surface running): it listens and speaks.
 *
 * Until the backend has said anything the page is its own room, as before;
 * a spoken command sent in that moment is refused by the backend itself.
 */

export const VOICE_SURFACE_MESSAGE = 'voice_surface';
export const VOICE_TURN_MESSAGE = 'voice_turn';
export const HOST = 'host';
export const CLIENT = 'client';

const UNTOLD = Object.freeze({ owner: CLIENT, surface: null, colocated: false, reason: '' });

export function createVoiceSurface() {
  let current = UNTOLD;
  const listeners = new Set();
  const guarded = new WeakSet();

  const hostOwns = () => current.owner === HOST;

  return {
    hostOwns,
    statement: () => current,

    /**
     * Take the backend's statement. Returns true when the owner changed (the
     * listeners have then been called with the new statement and the old owner).
     */
    apply(message) {
      if (!message || message.type !== VOICE_SURFACE_MESSAGE) return false;
      const owner = message.owner === HOST ? HOST : CLIENT;
      const previous = current.owner;
      current = Object.freeze({
        owner,
        surface: message.surface || null,
        colocated: Boolean(message.colocated),
        reason: message.reason || '',
      });
      if (owner === previous) return false;
      listeners.forEach((listener) => {
        try {
          listener(current, previous);
        } catch (err) {
          console.warn('[VoiceSurface] listener failed:', err);
        }
      });
      return true;
    },

    /** Call *listener(statement, previousOwner)* when the owner changes; returns the undo. */
    onChange(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },

    /**
     * Make *recognition* (a SpeechRecognition) unable to start while the host
     * owns the room -- at the one place every start goes through, whichever
     * of the page's restart paths asks. Returns the same object.
     */
    guard(recognition) {
      if (!recognition || typeof recognition.start !== 'function' || guarded.has(recognition)) {
        return recognition;
      }
      const start = recognition.start.bind(recognition);
      recognition.start = (...args) => (hostOwns() ? undefined : start(...args));
      guarded.add(recognition);
      return recognition;
    },
  };
}
