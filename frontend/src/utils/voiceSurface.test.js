import { CLIENT, HOST, VOICE_SURFACE_MESSAGE, createVoiceSurface } from './voiceSurface';

const host = { type: VOICE_SURFACE_MESSAGE, owner: 'host', surface: 'jarvis-audiod', colocated: true, reason: 'r' };
const own = { type: VOICE_SURFACE_MESSAGE, owner: 'client', surface: null, colocated: false, reason: 'elsewhere' };

describe('voiceSurface', () => {
  test('until the backend says anything the page is its own room', () => {
    const surface = createVoiceSurface();
    expect(surface.hostOwns()).toBe(false);
    expect(surface.statement().owner).toBe(CLIENT);
  });

  test('the backend statement is taken, and a change is announced once', () => {
    const surface = createVoiceSurface();
    const seen = [];
    surface.onChange((now, before) => seen.push([now.owner, before]));
    expect(surface.apply(host)).toBe(true);
    expect(surface.apply(host)).toBe(false); // told again: nothing changed
    expect(surface.hostOwns()).toBe(true);
    expect(surface.statement()).toEqual({ owner: HOST, surface: 'jarvis-audiod', colocated: true, reason: 'r' });
    expect(surface.apply(own)).toBe(true);
    expect(seen).toEqual([[HOST, CLIENT], [CLIENT, HOST]]);
  });

  test('a refusal carries the statement too', () => {
    const surface = createVoiceSurface();
    expect(surface.apply({ ...host, refused: 'spoken_command', detail: 'd' })).toBe(true);
    expect(surface.hostOwns()).toBe(true);
  });

  test('other messages and unknown owners leave the page its own room', () => {
    const surface = createVoiceSurface();
    expect(surface.apply({ type: 'voice_line', owner: 'host' })).toBe(false);
    expect(surface.apply(null)).toBe(false);
    expect(surface.apply({ type: VOICE_SURFACE_MESSAGE, owner: 'someone' })).toBe(false);
    expect(surface.hostOwns()).toBe(false);
  });

  test('a guarded recogniser cannot start while the host owns the room', () => {
    const surface = createVoiceSurface();
    const starts = [];
    const recognition = { start: (...args) => starts.push(args) };
    expect(surface.guard(recognition)).toBe(recognition);
    recognition.start();
    surface.apply(host);
    recognition.start();
    recognition.start();
    surface.apply(own);
    recognition.start('again');
    expect(starts).toEqual([[], ['again']]);
  });

  test('guarding twice wraps once, and what is not a recogniser is left alone', () => {
    const surface = createVoiceSurface();
    let count = 0;
    const recognition = { start: () => { count += 1; } };
    surface.guard(surface.guard(recognition));
    recognition.start();
    expect(count).toBe(1);
    expect(surface.guard(null)).toBe(null);
    expect(surface.guard({})).toEqual({});
  });

  test('a listener that throws does not stop the others', () => {
    const surface = createVoiceSurface();
    const seen = [];
    surface.onChange(() => { throw new Error('x'); });
    const undo = surface.onChange((now) => seen.push(now.owner));
    surface.apply(host);
    undo();
    surface.apply(own);
    expect(seen).toEqual([HOST]);
  });
});
