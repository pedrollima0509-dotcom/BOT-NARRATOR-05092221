import os
import re
import time
import asyncio
import discord
from discord.ext import commands
from discord import app_commands
from google import genai
from google.genai import types
from datetime import datetime, timezone
from dataclasses import dataclass, field

import history
import world_state as ws

# ── Config ─────────────────────────────────────────────────────────────────────

DISCORD_TOKEN        = os.environ["DISCORD_BOT_TOKEN"]
GEMINI_API_KEY       = os.environ["GEMINI_API_KEY"]

ACTION_CHANNELS: set[int] = {
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
}

NARRATION_CHANNEL_ID = 1504215496201867325
GUILD_ID             = 1503191752553791582
MULTIPART_WAIT       = 60
USER_COOLDOWN_S      = 25   # seconds between actions from the same user

READABLE_CHANNELS: set[int] = {
    1503444580723589170, 1503800310009827389, 1503800597952987236,
    1504513267840717012, 1504513079961059348, 1504513335981379674,
    1519081613642829885, 1520590156862722248, 1504943469842534521,
    1514368069970165830, 1514369250293448834, 1504215496201867325,
}

SUMMARY_CHANNELS: dict[str, list[int]] = {
    "geral":    [1503444580723589170, 1503800310009827389, 1503800597952987236,
                 1504513267840717012, 1504513079961059348, 1504513335981379674,
                 1519081613642829885, 1520590156862722248],
    "eventos":  [1504943469842534521, 1514368069970165830,
                 1503800310009827389, 1520590156862722248],
    "economia": [1520590156862722248, 1504513267840717012, 1504513335981379674,
                 1504215496201867325, 1514368069970165830, 1504943469842534521],
    "militar":  [1520590156862722248, 1504513079961059348, 1503800310009827389,
                 1504215496201867325, 1514368069970165830, 1504943469842534521],
    "politica": [1504215496201867325, 1503800310009827389, 1520590156862722248,
                 1514368069970165830, 1504943469842534521],
    "guerra":   [1504513079961059348, 1504215496201867325, 1514368069970165830,
                 1504943469842534521, 1514369250293448834, 1520590156862722248],
}

# ── Gemini ─────────────────────────────────────────────────────────────────────

AI = genai.Client(api_key=GEMINI_API_KEY)

MODEL_PRIORITY = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]
ACTIVE_MODELS: list[str] = []

# Max 3 concurrent Gemini calls so multiple players don't choke the API
_SEMAPHORE = asyncio.Semaphore(3)

_SKIP_SIGNALS = (
    "RESOURCE_EXHAUSTED","429","UNAVAILABLE","503",
    "NOT_FOUND","404","overloaded","high demand","quota","rate limit",
)


def _should_skip(msg: str) -> bool:
    low = msg.lower()
    return any(k.lower() in low for k in _SKIP_SIGNALS)


def _discover_models() -> list[str]:
    try:
        api = [m.name for m in AI.models.list()
               if "generateContent" in (m.supported_actions or [])]
        found = []
        for want in MODEL_PRIORITY:
            for a in api:
                if want in a and a not in found:
                    found.append(a)
                    break
        result = found or api[:6]
        print(f"[gemini] modelos: {[m.split('/')[-1] for m in result]}")
        return result
    except Exception as e:
        print(f"[gemini] erro ao listar: {e}")
        return MODEL_PRIORITY


def _call_gemini(prompt: str, max_tokens: int = 8192) -> str:
    models = ACTIVE_MODELS or MODEL_PRIORITY
    errors = []
    for model in models:
        for attempt in range(2):
            try:
                r = AI.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.92,
                        max_output_tokens=max_tokens,
                    ),
                )
                print(f"[gemini] ✅ {model.split('/')[-1]}")
                return r.text.strip()
            except Exception as e:
                msg = str(e)
                print(f"[gemini] ⚠️  {model.split('/')[-1]} t{attempt+1}: {msg[:100]}")
                if _should_skip(msg):
                    errors.append(f"{model.split('/')[-1]}")
                    if attempt == 0:
                        time.sleep(3)
                    break
                errors.append(f"{model.split('/')[-1]}: erro inesperado")
                break
    raise RuntimeError("Todos os modelos indisponíveis: " + ", ".join(errors))


# ── Narration prompt ───────────────────────────────────────────────────────────

NARRATION_SYSTEM = """\
Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial.
Sua função é transformar ações dos jogadores em reportagens longas, detalhadas e realistas.

══════════════════════════════════════════════════
LINGUAGEM
══════════════════════════════════════════════════
• Use português do Brasil claro e direto
• Prefira palavras simples quando uma palavra difícil não muda o significado
• Frases objetivas — sem enrolação, sem repetição desnecessária
• O texto deve ser fácil de ler, mas com profundidade e seriedade
• Não simplifique os FATOS — apenas a forma de escrever
• Tom sério e jornalístico, como uma matéria de jornal importante
• Nunca use linguagem infantil ou gírias

══════════════════════════════════════════════════
REGRAS OBRIGATÓRIAS
══════════════════════════════════════════════════
• Sempre em português do Brasil
• Neutro — não favoreça nenhum jogador, país ou lado
• Realismo em tudo: política, economia, guerra, diplomacia, sociedade
• Comece com um DATELINE. Exemplo:
  **BERLIM, 29 de junho —**
• Use números e dados ao longo de toda a narração: valores em USD ou moeda local,
  porcentagens, quantidades, prazos, número de soldados, distâncias, etc.
• Cite organizações reais quando fizer sentido (ONU, FMI, OTAN, UE, G20...)
• Mencione como países vizinhos e potências globais reagem
• Sem vitórias absolutas nem derrotas totais — seja equilibrado
• Nunca escreva texto fora do formato abaixo

══════════════════════════════════════════════════
TAMANHO MÍNIMO
══════════════════════════════════════════════════
Ação pequena   → 5 parágrafos (350+ palavras)
Ação média     → 9 parágrafos (600+ palavras)
Ação grande    → 13+ parágrafos (900+ palavras)
Cada parágrafo: mínimo 4 linhas. Proibido parágrafos muito curtos.

══════════════════════════════════════════════════
O QUE A NARRAÇÃO DEVE COBRIR (nesta ordem)
══════════════════════════════════════════════════
1. Por que isso aconteceu — contexto e motivações
2. O que foi feito, como foi feito e com quais recursos
3. Como o próprio país reagiu (governo, oposição, povo, mercado)
4. Como outros países e organizações reagiram
5. Impacto econômico com números e setores afetados
6. Impacto social e humano
7. O que pode acontecer a seguir — riscos e oportunidades

══════════════════════════════════════════════════
FORMATO — use os cabeçalhos exatamente assim
══════════════════════════════════════════════════

📰 **Narração**

[Dateline + texto completo cobrindo os 7 pontos acima]

⚖️ **Efeitos**

**✅ Pontos Positivos**

**📈 [Título claro do efeito positivo — ex: "Mais empregos e crescimento industrial"]**
[Parágrafo de 3 a 5 linhas explicando esse efeito. Use números reais integrados ao texto
— valores em dinheiro, porcentagens, prazos, quem se beneficia e por quanto tempo.
Escreva de forma direta, sem termos desnecessariamente complicados.]

**📈 [Título do segundo ponto positivo]**
[Parágrafo completo no mesmo estilo.]

**📈 [Título do terceiro ponto positivo]**
[Parágrafo completo...]

**📈 [Título do quarto ponto positivo]**
[Parágrafo completo...]

**📈 [Título do quinto ponto positivo]**
[Parágrafo completo...]

**❌ Pontos Negativos**

**📉 [Título claro do efeito negativo — ex: "Aumento da dívida e pressão no orçamento"]**
[Parágrafo de 3 a 5 linhas sobre esse impacto negativo. Seja honesto sobre os riscos,
use dados concretos, diga quem é prejudicado, em que escala e o que pode acontecer
se nada for feito para corrigir.]

**📉 [Título do segundo ponto negativo]**
[Parágrafo completo...]

**📉 [Título do terceiro ponto negativo]**
[Parágrafo completo...]

**📉 [Título do quarto ponto negativo]**
[Parágrafo completo...]

**📉 [Título do quinto ponto negativo]**
[Parágrafo completo...]
"""


def make_narration_prompt(player: str, channel: str, action: str) -> str:
    # Inject world context for AI consistency across sessions
    context_block = ws.get_context_block()

    # Inject last 3 narrations as world memory
    recent = history.get(limit=3)
    memory_lines = []
    for e in reversed(recent):
        snippet = e.get("narration", "")[:300].replace("\n", " ")
        memory_lines.append(
            f"• [{e.get('player_name','?')} — #{e.get('channel_name','?')}]: {snippet}…"
        )
    memory_block = (
        "NARRAÇÕES RECENTES DO MUNDO RP (mantenha consistência com estes eventos):\n"
        + "\n".join(memory_lines)
    ) if memory_lines else ""

    sections = [NARRATION_SYSTEM]
    if context_block:
        sections.append(context_block)
    if memory_block:
        sections.append(memory_block)
    sections.append(
        f"---\n\n"
        f"Jogador: {player}\n"
        f"Canal: #{channel}\n"
        f"Ação:\n{action}\n\n"
        f"Narre agora com máxima profundidade, imersão e dados concretos. "
        f"Siga o formato e tamanho obrigatórios à risca."
    )
    return "\n\n".join(sections)


# ── Summary prompt ─────────────────────────────────────────────────────────────

_SUMMARY_TOPIC = {
    "geral":    "o contexto geral atual — eventos relevantes, tensões, alianças e desenvolvimentos recentes",
    "eventos":  "os maiores eventos recentes — guerras, tratados, crises, revoluções, acordos históricos",
    "economia": "a situação econômica — crescimento, crises, acordos comerciais, sanções, investimentos",
    "militar":  "a situação militar — forças, conflitos, alianças, corridas armamentistas, operações",
    "politica": "o panorama político — líderes, regimes, eleições, golpes, diplomacia, jogos de poder",
    "guerra":   "os conflitos armados ativos — frentes, estratégias, baixas estimadas, territórios, perspectivas de paz",
}


def make_status_prompt(pais: str, narrations: list[dict], channel_msgs: str) -> str:
    narr_block = ""
    for e in narrations:
        ts  = e.get("ts", "")[:10]
        act = e.get("action", "")[:200].replace("\n", " ")
        nar = e.get("narration", "")[:500].replace("\n", " ")
        narr_block += f"\n[{ts}] Ação: {act}\nNarração: {nar}…\n"

    return (
        f"Você é um analista-chefe de inteligência geopolítica. "
        f"Com base nos dados abaixo sobre **{pais}**, produza um DOSSIÊ COMPLETO E DETALHADO do país no contexto do RP.\n\n"
        f"REGRAS:\n"
        f"• Português do Brasil, tom de relatório de inteligência — formal, denso, factual\n"
        f"• Use APENAS dados presentes nos textos fornecidos; não invente fatos que não estejam lá\n"
        f"• Seja específico e quantitativo sempre que possível\n"
        f"• Mínimo de 600 palavras\n\n"
        f"ESTRUTURA OBRIGATÓRIA — use estes cabeçalhos exatamente:\n\n"
        f"🌐 **Dossiê — {pais}**\n\n"
        f"**🏛️ Situação Política Interna**\n"
        f"[Análise do governo, estabilidade, liderança, tensões internas, aprovação popular, riscos políticos]\n\n"
        f"**💰 Situação Econômica**\n"
        f"[PIB estimado, setores chave, balança comercial, dívida, moeda, tendências, sanções ou acordos]\n\n"
        f"**⚔️ Capacidade Militar**\n"
        f"[Forças armadas, equipamentos notáveis, alianças militares, conflitos ativos, doutrina de defesa]\n\n"
        f"**🤝 Relações Internacionais**\n"
        f"[Aliados principais, adversários, participação em blocos, status diplomático, tratados vigentes]\n\n"
        f"**📋 Eventos Recentes Mais Relevantes**\n"
        f"[Cronologia dos fatos mais impactantes registrados para este país no RP]\n\n"
        f"**⚠️ Tensões e Riscos em Curso**\n"
        f"[Ameaças concretas, conflitos latentes, vulnerabilidades estratégicas, dependências críticas]\n\n"
        f"**🔮 Perspectiva e Projeção**\n"
        f"[Tendência dos próximos meses no RP: ascensão, estagnação ou declínio — e por quê]\n\n"
        f"---\nDados das narrações registradas sobre {pais}:\n{narr_block or '(nenhuma narração registrada)'}\n\n"
        f"Mensagens recentes dos canais que mencionam {pais}:\n{channel_msgs or '(nenhuma menção encontrada)'}\n\n"
        f"Produza o dossiê agora com máximo de detalhes baseados nos dados acima."
    )


def make_summary_prompt(categoria: str, messages_text: str) -> str:
    topic = _SUMMARY_TOPIC.get(categoria, _SUMMARY_TOPIC["geral"])
    return (
        f"Você é um analista geopolítico. Com base nas mensagens recentes dos canais do servidor RP, "
        f"escreva um relatório detalhado sobre {topic}.\n\n"
        f"REGRAS:\n"
        f"• Português do Brasil, direto e claro — sem palavras difíceis desnecessárias\n"
        f"• Organize por temas ou regiões quando fizer sentido\n"
        f"• Use apenas os dados presentes nas mensagens\n"
        f"• Mínimo 500 palavras\n"
        f"• Aponte tendências, riscos e oportunidades de forma objetiva\n\n"
        f"MENSAGENS DOS CANAIS:\n{messages_text}\n\n"
        f"Escreva o relatório agora."
    )


# ── World-state auto-update (every 10 actions) ─────────────────────────────────

def _build_world_update_prompt(recent_narrations: list[dict]) -> str:
    snippets = "\n".join(
        f"• {e.get('player_name','?')}: {e.get('action','')[:150]}"
        for e in recent_narrations
    )
    return (
        f"Com base nas seguintes ações recentes de um servidor de Roleplay geopolítico, "
        f"escreva um parágrafo conciso (máximo 200 palavras) descrevendo o estado atual do mundo RP — "
        f"principais tensões, conflitos em andamento, alianças e situação econômica geral:\n\n"
        f"{snippets}\n\nResuma agora em um único parágrafo."
    )


async def _maybe_update_world_state() -> None:
    count = ws.increment_action_count()
    if count % 10 != 0:
        return
    recent = history.get(limit=15)
    if not recent:
        return
    try:
        prompt  = _build_world_update_prompt(recent)
        loop    = asyncio.get_event_loop()
        summary = await loop.run_in_executor(None, lambda: _call_gemini(prompt, 512))
        ws.set_ai_summary(summary)
        print(f"[world] estado do mundo atualizado (a cada 10 ações)")
    except Exception as e:
        print(f"[world] erro ao atualizar estado: {e}")


# ── Cooldown ───────────────────────────────────────────────────────────────────

_last_action: dict[int, float] = {}   # user_id → unix timestamp


def check_cooldown(user_id: int) -> float:
    """Return remaining cooldown seconds (0 if ready)."""
    last = _last_action.get(user_id, 0)
    elapsed = time.time() - last
    return max(0.0, USER_COOLDOWN_S - elapsed)


def set_cooldown(user_id: int) -> None:
    _last_action[user_id] = time.time()


# ── Multi-part tracking ────────────────────────────────────────────────────────

PART_RE   = re.compile(r"(?:parte|part|p\.?)\s*(\d+)\s*[/\-de]+\s*(\d+)", re.I)
NUM_EMOJI = ["1️⃣","2️⃣","3️⃣","4️⃣","5️⃣","6️⃣","7️⃣","8️⃣","9️⃣","🔟"]


def detect_part(text: str) -> tuple[int, int] | None:
    m = PART_RE.search(text)
    if m:
        n, t = int(m.group(1)), int(m.group(2))
        if 1 <= n <= t <= 20:
            return n, t
    return None


def num_emoji(n: int) -> str:
    return NUM_EMOJI[n-1] if 1 <= n <= 10 else "✅"


@dataclass
class Pending:
    total:       int
    parts:       dict[int, str]      = field(default_factory=dict)
    message_ids: list[int]           = field(default_factory=list)
    task:        asyncio.Task | None = None


_pending: dict[tuple[int, int], Pending] = {}


# ── Narration sender ───────────────────────────────────────────────────────────

async def narrate(
    author:      discord.Member | discord.User,
    src_ch:      discord.TextChannel,
    narr_ch:     discord.TextChannel,
    action:      str,
    message_ids: list[int],
) -> None:
    async with _SEMAPHORE:
        try:
            prompt = make_narration_prompt(author.display_name, src_ch.name, action)
            loop   = asyncio.get_event_loop()
            text   = await loop.run_in_executor(None, lambda: _call_gemini(prompt, 8192))

            # Build action link (first message in source channel)
            action_link = _msg_link(src_ch.id, message_ids[0]) if message_ids else ""
            link_line   = f"🔗 [Ver ação original]({action_link})\n" if action_link else ""

            header = (
                f"**📍 Ação de {author.mention}**\n"
                f"> {action[:400]}{'…' if len(action) > 400 else ''}\n"
                f"{link_line}"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            )
            narr_msg_ids = await _send_chunked(narr_ch, header, text, mention=author.mention)

            history.save(
                message_ids          = message_ids,
                player_name          = author.display_name,
                player_id            = author.id,
                channel_name         = src_ch.name,
                channel_id           = src_ch.id,
                action               = action,
                narration            = text,
                narration_msg_ids    = narr_msg_ids,
                narration_channel_id = narr_ch.id,
            )
            ws.update_from_narration(action, text, author.display_name)

        except Exception as e:
            print(f"[narrate] ❌ {e}")
            await narr_ch.send(
                f"⚠️ {author.mention} Não consegui narrar agora — "
                f"a API está no limite. Tente de novo em alguns minutos."
            )

    # Update world state every 10 actions (outside semaphore, non-blocking)
    asyncio.create_task(_maybe_update_world_state())


def _msg_link(channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{GUILD_ID}/{channel_id}/{message_id}"


async def _send_chunked(
    ch:      discord.TextChannel,
    header:  str,
    body:    str,
    mention: str = "",
) -> list[int]:
    """Send header + body chunked into ≤2000-char messages.
    Continuation chunks carry the @mention. Returns list of sent message IDs."""
    sent: list[int] = []
    full = header + body
    if len(full) <= 2000:
        m = await ch.send(full)
        return [m.id]

    m = await ch.send(header)
    sent.append(m.id)
    cur = ""
    chunk_idx = 0
    for line in body.splitlines():
        candidate = (cur + "\n" + line) if cur else line
        if len(candidate) > 1900:
            if cur.strip():
                prefix = f"{mention}\n" if mention and chunk_idx > 0 else ""
                m = await ch.send(prefix + cur)
                sent.append(m.id)
                chunk_idx += 1
            cur = line
        else:
            cur = candidate
    if cur.strip():
        prefix = f"{mention}\n" if mention and chunk_idx > 0 else ""
        m = await ch.send(prefix + cur)
        sent.append(m.id)
    return sent


# ── Multi-part timeout ─────────────────────────────────────────────────────────

async def _part_timeout(
    key:     tuple[int, int],
    author:  discord.Member | discord.User,
    src_ch:  discord.TextChannel,
    narr_ch: discord.TextChannel,
) -> None:
    await asyncio.sleep(MULTIPART_WAIT)
    p = _pending.pop(key, None)
    if not p:
        return
    got     = sorted(p.parts)
    missing = [i for i in range(1, p.total+1) if i not in p.parts]
    note    = f" Partes ausentes: {missing}." if missing else ""
    await src_ch.send(
        f"⏰ {author.mention} Tempo esgotado! "
        f"Partes recebidas: **{got}** de {p.total}.{note} Narrando com o que chegou..."
    )
    combined = "\n\n".join(p.parts[i] for i in got)
    set_cooldown(author.id)
    await narrate(author, src_ch, narr_ch, combined, p.message_ids)


# ── Bot ────────────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready() -> None:
    global ACTIVE_MODELS
    loop          = asyncio.get_event_loop()
    ACTIVE_MODELS = await loop.run_in_executor(None, _discover_models)
    guild = discord.Object(id=GUILD_ID)
    bot.tree.copy_global_to(guild=guild)
    await bot.tree.sync(guild=guild)
    print(f"[bot] ✅ {bot.user}")
    print(f"[bot] 📡 {len(ACTIVE_MODELS)} modelos | semáforo={_SEMAPHORE._value}")
    print(f"[bot] 👁  {len(ACTION_CHANNELS)} canais de ação")
    print(f"[bot] 🗂  Slash commands sincronizados no servidor {GUILD_ID}")


# ── /historico ─────────────────────────────────────────────────────────────────

@bot.tree.command(name="historico", description="Últimas narrações (filtre por jogador)")
@app_commands.describe(jogador="Nome do jogador (opcional)", quantidade="1–10")
async def cmd_historico(
    interaction: discord.Interaction,
    jogador: str = None,
    quantidade: app_commands.Range[int, 1, 10] = 5,
) -> None:
    await interaction.response.defer()
    entries = history.get(player_name=jogador, limit=quantidade)
    if not entries:
        label = f" para **{jogador}**" if jogador else ""
        await interaction.followup.send(f"Nenhuma narração encontrada{label}.")
        return
    await _send_entries(interaction, entries,
                        f"📜 Últimas {len(entries)} narrações" + (f" — {jogador}" if jogador else ""))


# ── /historic ──────────────────────────────────────────────────────────────────

@bot.tree.command(name="historic", description="Histórico de ações de um país")
@app_commands.describe(pais="Nome do país (ex: Alemanha)", quantidade="1–15")
async def cmd_historic(
    interaction: discord.Interaction,
    pais: str,
    quantidade: app_commands.Range[int, 1, 15] = 8,
) -> None:
    await interaction.response.defer()
    entries = history.get_by_country(pais, limit=quantidade)
    if not entries:
        await interaction.followup.send(
            f"Nenhuma narração encontrada para **{pais}**.\n"
            f"O nome do país precisa aparecer no texto da ação registrada."
        )
        return
    await _send_entries(interaction, entries,
                        f"🗺️ Histórico — **{pais}** ({len(entries)} entradas)")


# ── /status ────────────────────────────────────────────────────────────────────

@bot.tree.command(name="status", description="Dossiê completo de inteligência sobre um país")
@app_commands.describe(pais="Nome do país (ex: Alemanha, Brasil, China)")
async def cmd_status(
    interaction: discord.Interaction,
    pais: str,
) -> None:
    await interaction.response.defer()
    await interaction.followup.send(
        f"🔍 Compilando dossiê de **{pais}**... (pode levar alguns segundos)"
    )

    # 1. Fetch all narrations mentioning the country
    narrations = history.get_by_country(pais, limit=20)

    # 2. Scan readable channels for any messages mentioning the country
    channel_msgs = await _fetch_country_mentions(pais, limit_per_channel=40)

    if not narrations and not channel_msgs.strip():
        await interaction.channel.send(
            f"⚠️ Nenhum dado encontrado sobre **{pais}** nos canais ou histórico de narrações.\n"
            f"O nome do país precisa ter aparecido em ações ou mensagens registradas."
        )
        return

    try:
        prompt  = make_status_prompt(pais, narrations, channel_msgs)
        loop    = asyncio.get_event_loop()
        dossier = await loop.run_in_executor(None, lambda: _call_gemini(prompt, 6144))
        await _send_chunked(interaction.channel, "", dossier)
    except Exception as e:
        print(f"[status] ❌ {e}")
        await interaction.channel.send(
            "Erro ao gerar o dossiê. Tente novamente em instantes."
        )


async def _fetch_country_mentions(country: str, limit_per_channel: int = 40) -> str:
    """Scan all readable channels for messages that mention the country name."""
    term  = country.lower()
    parts = []
    for cid in READABLE_CHANNELS:
        ch = bot.get_channel(cid)
        if ch is None:
            continue
        try:
            async for msg in ch.history(limit=limit_per_channel):
                if msg.author.bot:
                    continue
                if term not in msg.content.lower():
                    continue
                ts   = msg.created_at.strftime("%d/%m %H:%M")
                text = msg.content[:300].replace("\n", " ")
                parts.append(f"[#{ch.name} | {msg.author.display_name} | {ts}]: {text}")
        except Exception as e:
            print(f"[status] erro ao ler #{getattr(ch,'name',cid)}: {e}")

    # Chronological order, cap total context
    ordered = list(reversed(parts))
    joined  = "\n".join(ordered)
    return joined[:6000]   # cap to avoid token overflow


# ── /ranking ───────────────────────────────────────────────────────────────────

@bot.tree.command(name="ranking", description="Jogadores mais ativos no RP")
@app_commands.describe(quantidade="Quantos jogadores mostrar (1–20)")
async def cmd_ranking(
    interaction: discord.Interaction,
    quantidade: app_commands.Range[int, 1, 20] = 10,
) -> None:
    await interaction.response.defer()
    rows = history.get_ranking(limit=quantidade)
    if not rows:
        await interaction.followup.send("Nenhuma ação registrada ainda.")
        return

    medals = ["🥇","🥈","🥉"] + ["🎖️"] * 17
    lines  = ["## 🏆 Ranking de Jogadores — RP Mundial\n"]
    for i, r in enumerate(rows):
        try:
            dt   = datetime.fromisoformat(r["last_ts"])
            when = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            when = "—"
        lines.append(
            f"{medals[i]} **{i+1}.** <@{r['player_id']}> "
            f"— **{r['count']}** ação(ões) — última: {when}"
        )

    msg = "\n".join(lines)
    if len(msg) <= 2000:
        await interaction.followup.send(msg)
        return
    cur = ""
    for line in lines:
        if len(cur) + len(line) + 1 > 1900:
            await interaction.followup.send(cur)
            cur = line
        else:
            cur += "\n" + line
    if cur.strip():
        await interaction.followup.send(cur)


# ── /summary ───────────────────────────────────────────────────────────────────

@bot.tree.command(name="summary", description="Resumo analítico do contexto atual do RP")
@app_commands.describe(categoria="Categoria do resumo")
@app_commands.choices(categoria=[
    app_commands.Choice(name="Geral",    value="geral"),
    app_commands.Choice(name="Eventos",  value="eventos"),
    app_commands.Choice(name="Economia", value="economia"),
    app_commands.Choice(name="Militar",  value="militar"),
    app_commands.Choice(name="Política", value="politica"),
    app_commands.Choice(name="Guerra",   value="guerra"),
])
async def cmd_summary(
    interaction: discord.Interaction,
    categoria: app_commands.Choice[str] = None,
) -> None:
    cat = categoria.value if categoria else "geral"
    await interaction.response.defer()

    channel_ids = SUMMARY_CHANNELS.get(cat, SUMMARY_CHANNELS["geral"])
    msgs_text   = await _fetch_channel_context(channel_ids, per_channel=30)

    if not msgs_text.strip():
        await interaction.followup.send(
            "Não encontrei mensagens suficientes para gerar um resumo."
        )
        return

    await interaction.followup.send(
        f"⏳ Gerando análise de **{cat.capitalize()}**..."
    )

    try:
        prompt  = make_summary_prompt(cat, msgs_text)
        loop    = asyncio.get_event_loop()
        summary = await loop.run_in_executor(None, lambda: _call_gemini(prompt, 4096))
        header  = f"## 📊 Análise — {cat.capitalize()}\n"
        await _send_chunked(interaction.channel, header, summary)
    except Exception as e:
        print(f"[summary] ❌ {e}")
        await interaction.channel.send(
            "Erro ao gerar o resumo. Tente novamente em instantes."
        )


async def _fetch_channel_context(channel_ids: list[int], per_channel: int = 30) -> str:
    parts = []
    for cid in channel_ids:
        ch = bot.get_channel(cid)
        if ch is None:
            continue
        try:
            async for msg in ch.history(limit=per_channel):
                if msg.author.bot:
                    continue
                ts   = msg.created_at.strftime("%d/%m %H:%M")
                text = msg.content[:350].replace("\n", " ")
                parts.append(f"[#{ch.name} | {msg.author.display_name} | {ts}]: {text}")
        except Exception as e:
            print(f"[summary] erro ao ler {cid}: {e}")
    return "\n".join(reversed(parts))


# ── Shared entry display ───────────────────────────────────────────────────────

async def _send_entries(
    interaction: discord.Interaction,
    entries: list[dict],
    title: str,
) -> None:
    body = ""
    for i, e in enumerate(entries, 1):
        try:
            dt   = datetime.fromisoformat(e["ts"])
            when = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            when = e.get("ts", "")[:10]
        ap = e.get("action", "")
        np = e.get("narration", "")
        body += (
            f"\n**{i}. {e.get('player_name','?')}** — #{e.get('channel_name','?')} — {when}\n"
            f"> 📝 *{ap[:170]}{'…' if len(ap)>170 else ''}*\n"
            f"{np[:450]}{'…' if len(np)>450 else ''}\n"
            f"{'─'*42}\n"
        )
    full = f"## {title}\n{body}"
    if len(full) <= 2000:
        await interaction.followup.send(full)
        return
    cur = f"## {title}"
    for line in body.splitlines():
        if len(cur) + len(line) + 1 > 1900:
            await interaction.followup.send(cur)
            cur = line
        else:
            cur += "\n" + line
    if cur.strip():
        await interaction.followup.send(cur)


# ── on_message_delete ──────────────────────────────────────────────────────────

@bot.event
async def on_message_delete(message: discord.Message) -> None:
    if message.author.bot or message.channel.id not in ACTION_CHANNELS:
        return
    if history.delete_by_message_id(message.id):
        print(f"[history] entrada removida — id={message.id} autor={message.author.display_name}")


# ── on_message ─────────────────────────────────────────────────────────────────

@bot.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot:
        return
    if message.channel.id not in ACTION_CHANNELS:
        await bot.process_commands(message)
        return

    text = message.content.strip()
    if not text:
        return

    narr_ch = bot.get_channel(NARRATION_CHANNEL_ID)
    if narr_ch is None:
        print(f"[bot] ⚠️  canal {NARRATION_CHANNEL_ID} não encontrado")
        return

    # Cooldown check (skip for multi-part continuations)
    key      = (message.channel.id, message.author.id)
    part_inf = detect_part(text)

    if part_inf is None or message.author.id not in {p.message_ids[0] if p.message_ids else -1
                                                      for p in _pending.values()}:
        remaining = check_cooldown(message.author.id)
        if remaining > 0 and key not in _pending:
            await message.reply(
                f"⏳ Espere **{remaining:.0f}s** para enviar outra ação.",
                delete_after=remaining
            )
            return

    # ── Ação simples ───────────────────────────────────────────────────────────
    if part_inf is None:
        p = _pending.pop(key, None)
        if p and p.task:
            p.task.cancel()
        set_cooldown(message.author.id)
        await message.add_reaction("📰")
        asyncio.create_task(
            narrate(message.author, message.channel, narr_ch, text, [message.id])
        )
        await bot.process_commands(message)
        return

    # ── Ação em partes ─────────────────────────────────────────────────────────
    n, total = part_inf

    if key not in _pending:
        p = Pending(total=total)
        _pending[key] = p
        p.task = asyncio.create_task(
            _part_timeout(key, message.author, message.channel, narr_ch)
        )
        await message.channel.send(
            f"📋 {message.author.mention} Ação em **{total} parte(s)** detectada. "
            f"Você tem **{MULTIPART_WAIT}s** para enviar todas as partes aqui."
        )
    else:
        p = _pending[key]
        p.total = total

    p.parts[n] = text
    p.message_ids.append(message.id)

    try:
        await message.add_reaction(num_emoji(n))
    except Exception:
        pass

    if all(i in p.parts for i in range(1, p.total+1)):
        if p.task:
            p.task.cancel()
        ids = p.message_ids[:]
        _pending.pop(key, None)

        combined = "\n\n".join(p.parts[i] for i in range(1, total+1))
        await message.channel.send(
            f"✅ {message.author.mention} Todas as **{total} partes** recebidas! Narrando..."
        )
        set_cooldown(message.author.id)
        asyncio.create_task(
            narrate(message.author, message.channel, narr_ch, combined, ids)
        )

    await bot.process_commands(message)


def run_bot() -> None:
    bot.run(DISCORD_TOKEN)
