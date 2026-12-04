// 멘션 봇(@클로드·@코덱스·@제미나이) 듣기 — 봇마다 로그인해 **자기가 멘션된 글만** 파이썬(marina_mention.py handle)에 넘긴다.
// 판단(대상 방·핑퐁 예산·실행·게시)은 전부 파이썬. 설계: docs/superpowers/specs/2026-12-03-mention-bots-design.md
import { Client, Events, GatewayIntentBits, MessageType } from "discord.js";
import { spawn } from "node:child_process";
import { closeSync, openSync, readFileSync, utimesSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

type Env = Record<string, string | undefined>;

// 듣고 있다는 숨 — 방 세션 gate 는 이게 3분 넘게 없으면 막지 않는다(아무도 답 안 하는 글 방지)
function breathe(): void {
  const f = join(process.env.MARINA_HOME ?? join(homedir(), ".marina"), "mention-alive");
  try { closeSync(openSync(f, "a")); const now = new Date(); utimesSync(f, now, now); } catch {}
}

// 제미나이 작업 방 채널들 — sessions.json 의 kind "gemini" 기록. 글마다 다시 읽는다(작은 파일, 방을 새로 열어도 봇 재시작 없이)
export function geminiRooms(home: string = process.env.MARINA_HOME ?? join(homedir(), ".marina")): Set<string> {
  try {
    const items = JSON.parse(readFileSync(join(home, "sessions.json"), "utf8"));
    const list = Array.isArray(items) ? items : Array.isArray(items?.sessions) ? items.sessions : [];
    return new Set(list.filter((s: any) => s?.kind === "gemini" && s?.channelId).map((s: any) => String(s.channelId)));
  } catch {
    return new Set();
  }
}

export function startMentionBots(tokens: string, guild: string, py: string, script: string, childEnv: Env): void {
  let ready = 0;
  setInterval(() => { if (ready > 0) breathe(); }, 60000);
  // tokens = "gemini=<토큰>\nclaude=<토큰>" — 줄마다 하나
  for (const line of tokens.split("\n")) {
    const at = line.indexOf("=");
    if (at <= 0) continue;
    const llm = line.slice(0, at).trim();
    const token = line.slice(at + 1).trim();
    if (!llm || !token) continue;
    const client = new Client({
      // MessageContent: 멘션 글 본문을 읽어야 한다(개발자 포털에서 켬, 특권 인텐트)
      intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildMessages, GatewayIntentBits.MessageContent],
    });
    client.once(Events.ClientReady, (c) => {
      process.stderr.write(`mention ${llm}: ready as ${c.user.tag}\n`);
      ready += 1;
      breathe();
      spawn(py, [script, "save-id", llm, c.user.id], { env: childEnv, stdio: "ignore" });
    });
    client.on(Events.MessageCreate, (msg) => {
      if (msg.guildId !== guild || !client.user) return;
      if (msg.author.id === client.user.id) return;                    // 자기 글
      if (msg.type === MessageType.ThreadStarterMessage) return;
      // 제미나이 작업 방: 그 채널 글은 멘션 없이도 전부 제미나이가 받는다(형 2026-12-04, marina_mention.handle_room)
      if (llm === "gemini" && geminiRooms().has(msg.channelId)) {
        const child = spawn(py, [script, "room", "--channel", msg.channelId, "--message", msg.id],
          { env: childEnv, stdio: "ignore", detached: true });
        child.unref();
        return;
      }
      if (!msg.mentions.users.has(client.user.id)) return;             // 멘션된 것만(봇 글도 멘션됐을 때만)
      // 떼어 낸다 — LLM 이 몇 분 돌아도 다음 멘션을 막지 않게
      const child = spawn(py, [script, "handle", "--llm", llm, "--channel", msg.channelId, "--message", msg.id],
        { env: childEnv, stdio: "ignore", detached: true });
      child.unref();
    });
    client.on(Events.Error, (e) => process.stderr.write(`mention ${llm}: ${e}\n`));
    client.login(token).catch((e) => process.stderr.write(`mention ${llm}: login failed ${e}\n`));
  }
}
