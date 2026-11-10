// The voice side of a live Discord call, as a small process the Python worker starts for the length of a
// call and stops afterwards. Python cannot yet hear a Discord call (voice is end-to-end encrypted, and the
// receiving half is not available in Python); @discordjs/voice can. This process is only the carrier:
// it joins the voice channel, hands the owner's Opus packets to Python and plays the Opus packets Python
// sends. No audio is decoded, stored or interpreted here.
//
// Both directions on stdio, as frames: 1 byte kind ('J' JSON, 'O' one Opus packet), 4 bytes big-endian
// length, payload. The token arrives in the first JSON frame, never on the command line.
//   in:  J {op:'start', token, guildId, channelId, ownerId} · O packet to play · J {op:'end'} (end of what is
//        being said) · J {op:'stop'} (be quiet now) · J {op:'leave'}
//   out: J {event:'joined'|'idle'|'error'|'closed', …} · O packet heard from the owner

import { Readable } from 'node:stream';
import { Client, Events, GatewayIntentBits } from 'discord.js';
import {
  AudioPlayerStatus, EndBehaviorType, StreamType, VoiceConnectionStatus,
  createAudioPlayer, createAudioResource, entersState, joinVoiceChannel,
} from '@discordjs/voice';

const GAP_FRAMES = 250; // 5 s of nothing to say (the next sentence is being prepared) before the player gives up

function frame(kind, payload) {
  const head = Buffer.alloc(5);
  head.write(kind, 0, 'latin1');
  head.writeUInt32BE(payload.length, 1);
  process.stdout.write(Buffer.concat([head, payload]));
}
const tell = (event, more = {}) => frame('J', Buffer.from(JSON.stringify({ event, ...more })));

let client = null;
let connection = null;
let speech = null; // the stream of Opus packets being played
const player = createAudioPlayer({ behaviors: { maxMissedFrames: GAP_FRAMES } });
player.on(AudioPlayerStatus.Idle, () => { speech = null; tell('idle'); });
player.on('error', (error) => tell('error', { message: `lecture : ${error.message}` }));

function play(packet) {
  if (!speech) {
    speech = new Readable({ objectMode: true, read() {} });
    player.play(createAudioResource(speech, { inputType: StreamType.Opus }));
  }
  speech.push(packet);
}

function quiet() {
  if (speech) speech.destroy();
  speech = null;
  player.stop(true);
}

async function leave(code = 0) {
  try { connection?.destroy(); } catch { /* already gone */ }
  try { await client?.destroy(); } catch { /* already gone */ }
  tell('closed');
  process.stdout.write('', () => process.exit(code));
}

async function start({ token, guildId, channelId, ownerId }) {
  client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  client.once(Events.ClientReady, async () => {
    try {
      const guild = await client.guilds.fetch(guildId);
      connection = joinVoiceChannel({
        channelId, guildId, adapterCreator: guild.voiceAdapterCreator, selfDeaf: false, selfMute: false,
      });
      connection.subscribe(player);
      connection.on(VoiceConnectionStatus.Disconnected, async () => {
        try { // moved to another channel or a network blip: Discord reconnects within seconds, or the call is over
          await Promise.race([
            entersState(connection, VoiceConnectionStatus.Signalling, 5_000),
            entersState(connection, VoiceConnectionStatus.Connecting, 5_000),
          ]);
        } catch { await leave(); }
      });
      await entersState(connection, VoiceConnectionStatus.Ready, 30_000);
      const heard = connection.receiver.subscribe(ownerId, { end: { behavior: EndBehaviorType.Manual } });
      heard.on('data', (packet) => frame('O', packet));
      heard.on('error', (error) => tell('error', { message: `écoute : ${error.message}` }));
      tell('joined');
    } catch (error) {
      tell('error', { message: `salon vocal : ${error.message}` });
      await leave(1);
    }
  });
  try {
    await client.login(token);
  } catch (error) {
    tell('error', { message: `connexion : ${error.message}` });
    await leave(1);
  }
}

function handle(kind, payload) {
  if (kind === 'O') return play(payload);
  const message = JSON.parse(payload.toString());
  if (message.op === 'start') return start(message);
  if (message.op === 'end') return speech?.push(null);
  if (message.op === 'stop') return quiet();
  if (message.op === 'leave') return leave();
}

let pending = Buffer.alloc(0);
process.stdin.on('data', (chunk) => {
  pending = Buffer.concat([pending, chunk]);
  while (pending.length >= 5) {
    const length = pending.readUInt32BE(1);
    if (pending.length < 5 + length) break;
    const kind = String.fromCharCode(pending[0]);
    const payload = Buffer.from(pending.subarray(5, 5 + length)); // a copy: the player keeps packets after `pending` moves on
    pending = pending.subarray(5 + length);
    try { handle(kind, payload); } catch (error) { tell('error', { message: error.message }); }
  }
});
process.stdin.on('end', () => leave()); // the worker stopped: do not stay in the channel alone
process.on('SIGTERM', () => leave());
