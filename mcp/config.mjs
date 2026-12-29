import { homedir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';

export const ROOT = fileURLToPath(new URL('../', import.meta.url));
export const manifest = JSON.parse(readFileSync(new URL('./registry.json', import.meta.url), 'utf8'));
export const endpoint = new URL(manifest.url);
export const TOKEN_FILE = join(homedir(), manifest.auth.tokenFile.slice(2));
