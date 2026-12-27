import asyncio
import discord

from database import advance_story_stage, apply_story_rewards, get_lineups, get_story_stages, get_user_cards
from engine.data_loader import ALL_SLOTS, ITEM_METADATA, POSITION_MAPPING, STARTING_SLOTS, STORY_ARCS_BY_KEY, \
    STORY_ARC_ORDER, TEAM_CONFIG
from engine.game_logic import calculate_story_stage_rewards
from engine.match_simulation import run_match_simulation
from engine.mechanics_boosts import apply_lineup_boosts, prepare_match_matchup
from engine.opponent_generator import build_preset_team, unpack_opponent_team
from ui.utils import BaseCardRosterView, CardSelectMenu, LineupSelectMenu, build_lineup_card_preview_embed, \
    calculate_team_context, format_lineup_court_display, format_match_log_field_value, format_resonance_badge, \
    get_short_name, lock_view_ui, get_banner_file

STORY_ARC_META = {
    "summer_interhigh": {"label": "Arc 1: Summer Interhigh", "emoji": "☀️", "desc": "IH qualifiers & early brackets"},
    "tokyo_expedition": {"label": "Arc 2: Tokyo Expedition", "emoji": "🗼", "desc": "Practice matches in Tokyo"},
    "spring_prelims": {"label": "Arc 3: Spring Prelims", "emoji": "🌸", "desc": "Miyagi Spring High qualifiers"},
    "miyagi_training_camp": {"label": "Arc 4: Miyagi Training Camp", "emoji": "🏕️", "desc": "Intensive camp matchups"},
    "tokyo_nationals": {"label": "Arc 5: Tokyo Nationals", "emoji": "🏆", "desc": "The national tournament stage"},
}

# Load story configurations & item metadata shortcuts
DEFAULT_LINEUP_NAME = TEAM_CONFIG["default_lineup_name_format"]
COIN_EMOJI = ITEM_METADATA["coin"]["emoji"]
BALL_EMOJI = ITEM_METADATA["ball"]["emoji"]
VOUCHER_EMOJI = ITEM_METADATA["voucher"]["emoji"]


class StoryArcSelectMenu(discord.ui.Select):
    def __init__(self, current_arc: str):
        options = []
        for arc_key in STORY_ARC_ORDER:
            meta = STORY_ARC_META[arc_key]
            options.append(
                discord.SelectOption(
                    label=meta["label"],
                    emoji=meta["emoji"],
                    description=meta["desc"],
                    value=arc_key,
                    default=(arc_key == current_arc),
                )
            )

        super().__init__(
            placeholder="Select a story arc...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_arc = self.values[0]
        await self.view.update_screen(interaction, refresh_stages=True)

class StoryScreenView(BaseCardRosterView):
    def __init__(self, user_id: int, user_cards: list[dict], lineups: dict[int, dict] | None = None,
                 selected_card_id: str | None = None, story_stages: dict[str, int] | None = None,
                 selected_arc: str | None = None):
        super().__init__(user_id, user_cards, selected_card_id)
        self.lineups = lineups or {}
        self.selected_lineup_index = 1
        self._filtered_cards_cache: list[dict] | None = None
        self._render_boosted_stats: dict | None = None
        self.story_stages = story_stages or {}
        self.selected_arc = selected_arc or STORY_ARC_ORDER[0]
        self.current_stage: dict | None = None
        self.state = "opponent_select"  # States: "opponent_select", "lineup_select", "match_results"
        self.latest_match_result: dict | None = None
        self._unpacked_opponent: tuple[dict, list[dict], dict] | None = None
        self._opponent_team_context: dict | None = None
        self._set_opponent(self._resolve_stage())
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int, selected_card_id: str | None = None):
        user_cards, lineups, story_stages = await asyncio.gather(
            get_user_cards(user_id),
            get_lineups(user_id),
            get_story_stages(user_id),
        )

        view = cls(
            user_id=user_id,
            user_cards=user_cards,
            lineups=lineups,
            selected_card_id=selected_card_id,
            story_stages=story_stages,
            selected_arc=STORY_ARC_ORDER[0],
        )
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def get_filtered_cards(self) -> list[dict]:
        team_data = self.lineups.get(self.selected_lineup_index, {})
        card_lookup = {c["id"]: c for c in self.user_cards}
        return [card_lookup[cid] for slot in ALL_SLOTS if (cid := team_data.get(slot)) and cid in card_lookup]

    def build_content(self) -> str | None:
        if self.state in ("opponent_select", "match_results"):
            return None

        team_data = self.lineups.get(self.selected_lineup_index, {})
        return format_lineup_court_display(
            team_data,
            self.user_cards,
            self.selected_lineup_index,
            boosted_stats_map=self._render_boosted_stats,
        )

    def build_embed(self, target_card: dict | None) -> discord.Embed | None:
        arc_meta = STORY_ARC_META[self.selected_arc]
        stage = self.story_stages.get(self.selected_arc, 1)
        total_stages = len(STORY_ARCS_BY_KEY[self.selected_arc])

        checkpoint_stage = (
            self.latest_match_result["cleared_stage"]
            if self.state == "match_results" and self.latest_match_result
            else stage
        )
        is_checkpoint = (
            (self.state == "match_results" or self.current_stage is not None)
            and checkpoint_stage % 10 == 0
        )

        # State 1: Opponent Selection
        if self.state == "opponent_select":
            is_cleared = self._is_arc_cleared()
            title_progress = "" if is_cleared else f" ({stage}/{total_stages})"
            embed = discord.Embed(
                title=f"{arc_meta['emoji']} {arc_meta['label']}{title_progress}",
            )
            if is_cleared:
                embed.description = f"All {total_stages} stages in this arc are cleared!"
            else:
                lineup, _, _ = self._unpacked_opponent
                ctx = self._opponent_team_context
                synergy_val = f"{ctx['active_synergy_school']}" if ctx['active_synergy_school'] else "None"

                embed.description = (
                    f"{'> 🔥 **Checkpoint Rival**\n\n' if is_checkpoint else ''}"
                    f"• **Opponent:** {self.current_stage['emoji']} {self.current_stage['name']}\n"
                    f"• **Power:** ⚡ {ctx['team_power']:,}\n"
                    f"• **Synergy:** 🏫 {synergy_val}\n"
                    f"• **Specialty:** 🎯 {ctx['active_specialty_name']}\n"
                    f"• **Bonds:** 🤝 {ctx['active_bonds_count']} Active"
                )

                player_lines = []
                for slot, label in POSITION_MAPPING.items():
                    p_data = lineup.get(slot)
                    if p_data:
                        player_lines.append(
                            f"• **[{label}]:** {get_short_name(p_data['name'])} "
                            f"*({p_data['rarity']} | Lv.{p_data['level']} | {format_resonance_badge(p_data['resonance'])})*"
                        )
                embed.add_field(name="🎽 Opponent Lineup", value="\n".join(player_lines) or "None", inline=False)

                stage_rewards = calculate_story_stage_rewards(stage)
                embed.add_field(
                    name="🎁 Story Rewards",
                    value=self._format_reward_line(stage_rewards, prefix="• **First Clear:**"),
                    inline=False,
                )

        # State 2: Post-Match Results
        elif self.state == "match_results":
            res = self.latest_match_result
            won = res["won"]
            lineup_data = self.lineups.get(self.selected_lineup_index, {})
            user_name = lineup_data.get("lineup_name") or DEFAULT_LINEUP_NAME.format(self.selected_lineup_index)
            opp_name = (res.get("stage") or {}).get("name", f"Stage {stage}")

            if won and self._is_arc_cleared(res["advanced_to"]):
                status_line = f"All {total_stages} stages in this arc are cleared!"
            elif won:
                status_line = f"Stage cleared! Advanced to Stage {res['advanced_to']}."
            else:
                status_line = "Stage progress unchanged. Try again anytime."

            rewards_line = ""
            if won and res.get("rewards"):
                rewards_line = self._format_reward_line(res["rewards"], prefix="🎁 **Rewards Earned:**")

            lines = [
                f"🆚 **{user_name}** `{res['user_score']}` - `{res['opponent_score']}` **{opp_name}**",
            ]
            if rewards_line:
                lines.append(rewards_line)
            lines.append(status_line)

            embed = discord.Embed(
                title=f"📖 Story Results - {'VICTORY' if won else 'DEFEAT'}",
                description="\n".join(lines),
            )
            embed.add_field(name="📜 Match Log", value=format_match_log_field_value(res["match_log"]), inline=False)

        # State 3: Lineup Selection & Card Preview
        elif self.state == "lineup_select":
            team_data = self.lineups.get(self.selected_lineup_index, {})
            return build_lineup_card_preview_embed(
                target_card,
                team_data,
                self.user_cards,
                boosted_stats_map=self._render_boosted_stats,
            )

        embed.color = discord.Color.gold() if is_checkpoint else discord.Color.blurple()
        return embed

    def _setup_components(self):
        self.clear_items()

        if self.state == "opponent_select":
            is_completed = self.current_stage is None

            # Row 0: Story Arc Dropdown
            self.add_item(StoryArcSelectMenu(self.selected_arc))

            # Row 1: Challenge & Back buttons
            btn_challenge = discord.ui.Button(label="Arc Cleared" if is_completed else "Challenge",
                                              style=discord.ButtonStyle.success, disabled=is_completed, row=1)
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=1)

            btn_challenge.callback = self._handle_challenge
            btn_back.callback = self._handle_back

            self.add_item(btn_challenge)
            self.add_item(btn_back)

        elif self.state == "lineup_select":
            self._filtered_cards_cache, page_cards, max_pages, page_info = self._setup_pagination()
            lineup_names_map = {i: data.get("lineup_name", DEFAULT_LINEUP_NAME.format(i)) for i, data in self.lineups.items()}

            # Row 0: Lineup Selector
            self.add_item(LineupSelectMenu(self.selected_lineup_index, lineup_names_map))

            # Row 1: Cards Dropdown
            self.add_item(CardSelectMenu(page_cards, self.selected_card_id, page_info, row=1))

            # Row 2: Pre-Match Action Buttons (Play & Back to Story Menu)
            btn_play_match = discord.ui.Button(label="Play Match", style=discord.ButtonStyle.success, emoji="⚔️", row=2)
            btn_back_arc = discord.ui.Button(label="Back to Story Menu", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2)

            btn_play_match.callback = self._handle_play_match
            btn_back_arc.callback = self._handle_back_to_opponent

            self.add_item(btn_play_match)
            self.add_item(btn_back_arc)

        elif self.state == "match_results":
            won = bool(self.latest_match_result and self.latest_match_result["won"])

            # Row 0: Post-Match Actions (Play Again & Back to Main Menu)
            btn_play_again = discord.ui.Button(label="Play Next" if won else "Try Again",
                style=discord.ButtonStyle.success, emoji="⚔️", row=0)

            btn_back_menu = discord.ui.Button(label="Back to Main Menu", style=discord.ButtonStyle.secondary, emoji="⬅️", row=0)

            btn_play_again.callback = self._handle_play_again
            btn_back_menu.callback = self._handle_back

            self.add_item(btn_play_again)
            self.add_item(btn_back_menu)

    async def update_screen(self, interaction: discord.Interaction, refresh_stages: bool = False):
        if refresh_stages:
            self.story_stages = await get_story_stages(self.user_id)

        next_stage = self._resolve_stage()
        if refresh_stages or next_stage is not self.current_stage:
            self._set_opponent(next_stage)

        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_challenge(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "lineup_select"
        await self.update_screen(interaction)

    async def _handle_back_to_opponent(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "opponent_select"
        self.selected_card_id = None
        await self.update_screen(interaction)

    async def _handle_play_match(self, interaction: discord.Interaction):
        team_data = self.lineups.get(self.selected_lineup_index, {})
        if not all(team_data.get(slot) for slot in STARTING_SLOTS):
            await interaction.response.send_message(
                f"❌ Fill all **{len(STARTING_SLOTS)}** starting positions on this lineup before starting a match!",
                ephemeral=True,
            )
            return

        await lock_view_ui(self, interaction)
        _, opp_cards_list, opp_slot_to_id = self._unpacked_opponent

        user_stats, opponent_stats = prepare_match_matchup(
            user_lineup_data=team_data,
            user_cards=self.user_cards,
            opponent_lineup_data=opp_slot_to_id,
            opponent_cards=opp_cards_list,
        )

        result = run_match_simulation(user_stats, opponent_stats)
        won = result["user_score"] > result["opponent_score"]

        cleared_stage = self.story_stages.get(self.selected_arc, 1)
        rewards = None
        advanced_to = None
        if won:
            rewards = calculate_story_stage_rewards(cleared_stage)
            await apply_story_rewards(self.user_id, rewards)
            advanced_to = await advance_story_stage(self.user_id, self.selected_arc)
            self.story_stages[self.selected_arc] = advanced_to

        self.latest_match_result = {
            **result,
            "won": won,
            "stage": self.current_stage,
            "cleared_stage": cleared_stage,
            "rewards": rewards,
            "advanced_to": advanced_to,
        }

        self.state = "match_results"
        self.selected_card_id = None
        await self.update_screen(interaction)

    async def _handle_play_again(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "opponent_select"
        await self.update_screen(interaction)

    def _resolve_stage(self) -> dict | None:
        arc_stages = STORY_ARCS_BY_KEY[self.selected_arc]
        stage_num = max(1, self.story_stages.get(self.selected_arc, 1))
        return arc_stages[stage_num - 1] if stage_num <= len(arc_stages) else None

    def _is_arc_cleared(self, stage_num: int | None = None) -> bool:
        total_stages = len(STORY_ARCS_BY_KEY[self.selected_arc])
        target_stage = self.story_stages.get(self.selected_arc, 1) if stage_num is None else stage_num
        return target_stage > total_stages

    @staticmethod
    def _format_reward_line(rewards: dict, prefix: str = "") -> str:
        parts = [
            f"+{rewards['scout_coins']:,} {COIN_EMOJI}",
            f"+{rewards['practice_balls']:,} {BALL_EMOJI}",
        ]
        if rewards.get("drink_vouchers"):
            parts.append(f"+{rewards['drink_vouchers']:,} {VOUCHER_EMOJI}")
        joined = " ".join(parts)
        return f"{prefix} {joined}".strip() if prefix else joined

    def _set_opponent(self, stage: dict | None):
        self.current_stage = stage
        if stage is None:
            self._unpacked_opponent = ({}, [], {})
            self._opponent_team_context = None
            return

        opponent_payload = build_preset_team(stage)
        lineup, cards_list, slot_to_id = unpack_opponent_team(opponent_payload)
        self._unpacked_opponent = (lineup, cards_list, slot_to_id)
        self._opponent_team_context = calculate_team_context(slot_to_id, cards_list)

    def _get_screen_payload(self) -> tuple[str | None, discord.Embed | None, list[discord.File]]:
        if self.state == "lineup_select":
            team_data = self.lineups.get(self.selected_lineup_index, {})
            self._render_boosted_stats = apply_lineup_boosts(team_data, self.user_cards)

        filtered_cards = self._filtered_cards_cache if self.state == "lineup_select" else None
        target_card = self._get_target_card(filtered_cards) if filtered_cards is not None else None

        try:
            content = self.build_content()
            embed = self.build_embed(target_card=target_card)
        finally:
            self._render_boosted_stats = None

        if self.state == "opponent_select" and self.current_stage is None:
            attachment = get_banner_file(self.selected_arc, category="story")
            if embed and attachment:
                embed.set_image(url=f"attachment://{attachment.filename}")
            attachments = [attachment] if attachment else []
        elif self.state in ("opponent_select", "match_results"):
            attachments = []
        else:
            attachments = self._get_target_card_attachments(filtered_cards) if embed else []

        return content, embed, attachments