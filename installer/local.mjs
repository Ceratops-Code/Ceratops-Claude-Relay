import { listSessions, getSessionMessages, query } from '@anthropic-ai/claude-agent-sdk';
import { join } from 'node:path';
import { homedir } from 'node:os';
import { realpath, stat } from 'node:fs/promises';

export async function listLocalProjects() {
  const paths = new Set();
  for (const entry of await listSessions()) {
    if (typeof entry.cwd !== 'string') continue;
    try {
      const dir = await realpath(entry.cwd);
      if ((await stat(dir)).isDirectory()) paths.add(dir);
    } catch (err) {
      if (!['ENOENT', 'ENOTDIR', 'EACCES', 'EPERM'].includes(err.code)) throw err;
    }
  }
  if (!paths.size) paths.add(await realpath(process.cwd()));
  return [...paths].sort();
}

// The caller supplies canonical project paths from the PC, never paths from the phone.
export async function listLocalSessions(projects) {
  const sessions = [];
  for (const dir of projects) {
    for (const entry of await listSessions({ dir, includeWorktrees: false })) {
      sessions.push({
        id: entry.sessionId, project: dir,
        title: entry.customTitle || entry.summary || entry.firstPrompt || 'Untitled',
        modified: entry.lastModified
      });
    }
  }
  return sessions.sort((a, b) => b.modified - a.modified);
}

export async function readLocalSession({ id, project }) {
  const history = await getSessionMessages(id, { dir: project });
  const messages = [];
  for (const entry of history) {
    const content = entry.message?.content;
    const text = typeof content === 'string' ? content :
      (content ?? []).filter(block => block.type === 'text').map(block => block.text).join('\n');
    if (text && !entry.parent_tool_use_id) messages.push({ role: entry.type, text });
  }
  return messages;
}

export async function runLocalTurn({ id, project, resume, prompt, controller, emit, requestPermission }, execution = {}) {
  const options = {
    cwd: project,
    pathToClaudeCodeExecutable: join(homedir(), '.local', 'bin', 'claude.exe'),
    abortController: controller,
    permissionMode: 'default',
    settingSources: ['user', 'project', 'local'],
    includePartialMessages: true,
    persistSession: true,
    ...execution,
    canUseTool: requestPermission,
    ...(resume ? { resume: id } : { sessionId: id })
  };
  const conversation = query({ prompt, options });
  let streamed = false;
  try {
    for await (const message of conversation) {
      if (message.parent_tool_use_id) continue;
      if (message.type === 'stream_event') {
        const event = message.event;
        if (event.type === 'content_block_delta' && event.delta.type === 'text_delta') {
          streamed = true;
          emit({ type: 'text', text: event.delta.text });
        }
      } else if (message.type === 'assistant') {
        if (message.error) throw new Error('Claude Code reported ' + message.error);
        if (!streamed) {
          for (const block of message.message.content) {
            if (block.type === 'text') emit({ type: 'text', text: block.text });
          }
        }
        streamed = false;
      } else if (message.type === 'result') {
        if (message.is_error) throw new Error('Claude Code could not finish. Check sign-in and project access.');
        return;
      }
    }
    throw new Error('Claude Code stopped before returning a result.');
  } finally {
    conversation.close();
  }
}
