import { execFileSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { chmodSync, mkdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { endpoint, manifest, ROOT, TOKEN_FILE } from './config.mjs';

if (process.platform !== 'darwin') throw new Error('The LocalTTS LaunchAgent requires macOS.');
execFileSync(join(ROOT, 'localtts'), ['doctor'], { cwd: ROOT, stdio: 'inherit' });
const ffmpeg = execFileSync('/usr/bin/which', ['ffmpeg'], { encoding: 'utf8' }).trim();
const path = [dirname(ffmpeg), '/usr/bin', '/bin', '/usr/sbin', '/sbin'].join(':');

const dataDir = dirname(TOKEN_FILE);
const agentDir = join(homedir(), 'Library', 'LaunchAgents');
const plist = join(agentDir, `${manifest.launchAgent}.plist`);
const domain = `gui/${process.getuid()}`;
const service = `${domain}/${manifest.launchAgent}`;
const launchctl = (args, stdio = 'inherit') => execFileSync('/bin/launchctl', args, { stdio });

function xmlString(value) {
  return `<string>${value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')}</string>`;
}

mkdirSync(dataDir, { recursive: true, mode: 0o700 });
mkdirSync(agentDir, { recursive: true });
try {
  writeFileSync(TOKEN_FILE, `${randomBytes(32).toString('hex')}\n`, { flag: 'wx', mode: 0o600 });
} catch (error) {
  if (error.code !== 'EEXIST') throw error;
}
chmodSync(TOKEN_FILE, 0o600);

writeFileSync(plist, `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>${xmlString(manifest.launchAgent)}
  <key>ProgramArguments</key>
  <array>${xmlString(process.execPath)}${xmlString(join(ROOT, 'mcp', 'server.mjs'))}</array>
  <key>WorkingDirectory</key>${xmlString(ROOT)}
  <key>EnvironmentVariables</key><dict><key>PATH</key>${xmlString(path)}</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key>${xmlString(join(dataDir, 'mcp.log'))}
  <key>StandardErrorPath</key>${xmlString(join(dataDir, 'mcp-error.log'))}
</dict>
</plist>
`, { mode: 0o644 });
execFileSync('/usr/bin/plutil', ['-lint', plist], { stdio: 'inherit' });

let loaded = false;
try {
  launchctl(['print', service], 'ignore');
  loaded = true;
} catch (error) {
  if (error.status === null) throw error;
}
if (loaded) launchctl(['bootout', service]);
launchctl(['enable', service]);
launchctl(['bootstrap', domain, plist]);
console.log(`Installed ${manifest.launchAgent} for ${endpoint}. Token file: ${TOKEN_FILE}`);
