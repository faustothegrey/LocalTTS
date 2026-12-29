import { execFile } from 'node:child_process';
import { timingSafeEqual } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { createServer } from 'node:http';
import { isAbsolute, join } from 'node:path';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { z } from 'zod';
import { endpoint, ROOT, TOKEN_FILE } from './config.mjs';
import { readTranscripts, startListening, stopListening } from './listener.mjs';

const token = (await readFile(TOKEN_FILE, 'utf8')).trim();
if (!/^[a-f0-9]{64}$/.test(token)) throw new Error('Invalid LocalTTS MCP token file.');
const authorization = Buffer.from(`Bearer ${token}`);
const allowedHosts = new Set([endpoint.host, `localhost:${endpoint.port}`]);
const outputDir = join(ROOT, 'output', 'mcp');

function runLocalTTS(args, { input, signal }) {
  return new Promise((resolve, reject) => {
    const child = execFile(join(ROOT, 'localtts'), args, { cwd: ROOT, signal }, (error, stdout, stderr) => {
      if (error) {
        const detail = stderr.trim().split('\n').at(-1);
        reject(new Error(detail || `LocalTTS ${args[0]} failed (${error.code ?? error.signal}).`));
        return;
      }
      resolve(stdout.trim());
    });
    // The process may exit before reading all input. execFile reports its failure separately.
    child.stdin.on('error', () => {});
    child.stdin.end(input);
  });
}

function createMcpServer() {
  const server = new McpServer({ name: 'localtts', version: '0.1.0' });
  server.registerTool('synthesize_speech', {
    description: 'Generate a WAV file on this Mac and return its absolute path. Playback uses the Mac speakers when requested.',
    inputSchema: z.strictObject({
      text: z.string().max(10000).refine(value => value.trim().length > 0, 'Supply text to speak.'),
      language: z.enum(['en', 'it']).default('en'),
      engine: z.enum(['piper', 'macos']).default('piper'),
      play: z.boolean().default(false),
    }),
    annotations: { destructiveHint: false, idempotentHint: false, openWorldHint: false },
  }, async ({ text, language, engine, play }, { signal }) => {
    await mkdir(outputDir, { recursive: true, mode: 0o700 });
    const directory = await mkdtemp(join(outputDir, 'speech-'));
    const path = join(directory, 'speech.wav');
    const args = ['tts', '--language', language, '--engine', engine, '--output', path];
    if (play) args.push('--play');
    try {
      await runLocalTTS(args, { input: text, signal });
    } catch (error) {
      await rm(directory, { recursive: true, force: true });
      throw error;
    }
    return {
      content: [{ type: 'text', text: path }],
      structuredContent: { path, mimeType: 'audio/wav' },
    };
  });

  server.registerTool('transcribe_audio', {
    description: 'Transcribe an audio file already on this Mac using local multilingual Whisper.',
    inputSchema: z.strictObject({
      path: z.string().refine(value => isAbsolute(value) && !value.includes('\0'), 'Enter an absolute local file path.'),
      language: z.enum(['auto', 'en', 'it']).default('auto'),
      model: z.enum(['base', 'small', 'medium']).default('base'),
    }),
    annotations: { readOnlyHint: true, openWorldHint: false },
  }, async ({ path, language, model }, { signal }) => {
    const source = await stat(path, { throwIfNoEntry: false });
    if (!source?.isFile()) throw new Error(`Audio file not found: ${path}`);
    const text = await runLocalTTS(['stt', '--language', language, '--model', model, path], { signal });
    return { content: [{ type: 'text', text }], structuredContent: { text } };
  });

  function listeningTool(name, config, run) {
    server.registerTool(name, config, async (args, { signal }) => {
      const result = await run(args, signal);
      return { content: [{ type: 'text', text: JSON.stringify(result) }], structuredContent: result };
    });
  }

  const sessionId = z.uuid().describe('Listening session ID returned by start_listening.');
  listeningTool('start_listening', {
    description: 'Listen to the Mac’s current default audio input and transcribe speech after pauses. Reuse an active session with the same language.',
    inputSchema: z.strictObject({ language: z.enum(['auto', 'en', 'it']).default('auto') }),
    annotations: { destructiveHint: false, idempotentHint: true, openWorldHint: false },
  }, ({ language }) => startListening(language));

  listeningTool('read_transcripts', {
    description: 'Wait for newly completed speech and return transcripts after a cursor. Call repeatedly with the returned cursor.',
    inputSchema: z.strictObject({
      sessionId,
      after: z.number().int().nonnegative().default(0).describe('Cursor from the previous result. Use 0 for the first call.'),
      waitSeconds: z.number().int().min(0).max(25).default(20),
    }),
    annotations: { readOnlyHint: true, openWorldHint: false },
  }, readTranscripts);

  listeningTool('stop_listening', {
    description: 'Stop capturing audio for a listening session. Check read_transcripts for the final state.',
    inputSchema: z.strictObject({ sessionId }),
    annotations: { destructiveHint: false, idempotentHint: true, openWorldHint: false },
  }, ({ sessionId: id }) => stopListening(id));
  return server;
}

function reject(res, status, headers = {}) {
  res.writeHead(status, headers).end();
}

createServer(async (req, res) => {
  if (!allowedHosts.has(req.headers.host) || req.headers.origin !== undefined) return reject(res, 403);
  if (req.url !== endpoint.pathname) return reject(res, 404);
  const actual = Buffer.from(req.headers.authorization ?? '');
  if (actual.length !== authorization.length || !timingSafeEqual(authorization, actual)) {
    return reject(res, 401, { 'WWW-Authenticate': 'Bearer realm="LocalTTS"' });
  }
  if (req.method !== 'POST') return reject(res, 405, { Allow: 'POST' });

  const server = createMcpServer();
  const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
  res.once('close', () => server.close().catch(error => console.error(error.message)));
  try {
    await server.connect(transport);
    await transport.handleRequest(req, res);
  } catch (error) {
    console.error('MCP request failed:', error.message);
    if (!res.headersSent) reject(res, 500);
    else res.end();
  }
}).listen(Number(endpoint.port), endpoint.hostname, () => console.log(`LocalTTS MCP listening on ${endpoint}`));
