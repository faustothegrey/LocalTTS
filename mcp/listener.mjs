import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { ROOT } from './config.mjs';

const MAX_TRANSCRIPTS = 100;
let session;

function status(current) {
  return {
    sessionId: current.id,
    state: current.state,
    language: current.language,
    device: current.device,
    ...(current.error && { error: current.error }),
  };
}

function findSession(id) {
  if (session?.id !== id) throw new Error('Listening session is unavailable. Call start_listening for the current session.');
  return session;
}

export function startListening(language) {
  if (session?.child) {
    if (session.language !== language || session.state === 'stopping') {
      throw new Error('A listening session is already active. Stop it and wait for it to finish before starting another.');
    }
    return status(session);
  }

  const child = spawn(join(ROOT, 'localtts'), ['live', '--device', 'default', '--language', language, '--json'], {
    cwd: ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  const current = {
    id: randomUUID(), child, state: 'starting', language, device: null,
    sequence: 0, transcripts: [], events: new EventEmitter(),
  };
  current.events.setMaxListeners(0);
  session = current;

  createInterface({ input: child.stdout }).on('line', line => {
    let message;
    try {
      message = JSON.parse(line);
    } catch (error) {
      current.error = `Invalid live transcription output: ${error.message}`;
      child.kill('SIGINT');
      return;
    }
    if (message.event === 'ready') {
      current.device = message.device;
      if (current.state === 'starting') current.state = 'listening';
    } else if (message.event === 'transcript') {
      current.transcripts.push({ sequence: ++current.sequence, text: message.text });
      if (current.transcripts.length > MAX_TRANSCRIPTS) current.transcripts.shift();
      current.events.emit('available');
    }
  });

  let diagnostics = '';
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', chunk => { diagnostics = (diagnostics + chunk).slice(-4096); });
  child.once('error', error => { current.error = error.message; });
  child.once('close', (code, signal) => {
    const stopped = current.state === 'stopping' && (code === 0 || code === 130 || signal === 'SIGINT');
    current.child = null;
    if (!stopped || current.error) {
      const details = diagnostics.trim().split('\n');
      current.error ??= details.findLast(line => line.startsWith('Error: ')) ??
        (details.at(-1) || `Live transcription exited (${code ?? signal}).`);
      current.state = 'failed';
    } else {
      current.state = 'stopped';
    }
    current.events.emit('available');
  });
  return status(current);
}

export async function readTranscripts({ sessionId, after, waitSeconds }, signal) {
  const current = findSession(sessionId);
  if (after > current.sequence) throw new Error('Transcript cursor is ahead of this session.');
  const running = current.state === 'starting' || current.state === 'listening';
  if (running && after === current.sequence && waitSeconds > 0) {
    const deadline = AbortSignal.timeout(waitSeconds * 1000);
    try {
      await once(current.events, 'available', { signal: AbortSignal.any([signal, deadline]) });
    } catch (error) {
      if (signal.aborted || !deadline.aborted) throw error;
    }
  }
  const transcripts = current.transcripts.filter(item => item.sequence > after);
  return {
    ...status(current),
    transcripts,
    cursor: transcripts.at(-1)?.sequence ?? after,
    missed: transcripts.length ? transcripts[0].sequence - after - 1 : 0,
  };
}

export function stopListening(id) {
  const current = findSession(id);
  if (current.child && current.state !== 'stopping') {
    current.state = 'stopping';
    current.child.kill('SIGINT');
    current.events.emit('available');
  }
  return status(current);
}
