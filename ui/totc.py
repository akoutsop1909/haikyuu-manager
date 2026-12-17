import asyncio
from pathlib import Path
import discord

from database import get_lineups, get_user_cards, get_totc_rotation_info, get_user_totc_stats, reset_totc_periods, \
    record_totc_match, apply_totc_milestone_rewards
from engine.data_loader import STARTING_SLOTS, TEAM_CONFIG, TOTC_CONFIG, ITEM_METADATA
from engine.match_simulation import run_match_simulation
from engine.mechanics_boosts import apply_lineup_boosts, prepare_match_matchup
from engine.opponent_generator import build_preset_team, unpack_opponent_team
from ui.utils import BaseCardRosterView, CardSelectMenu,LineupSelectMenu, add_card_metadata_fields, calculate_team_context, \
    create_card_embed, format_lineup_court_display, get_banner_file, lock_view_ui, shorten_log_names

# Load TOTC configurations & item metadata shortcuts
DEFAULT_LINEUP_NAME = TEAM_CONFIG["default_lineup_name_format"]
MAX_RALLIES = TOTC_CONFIG["max_rallies"]
MILESTONES = TOTC_CONFIG["milestones"]

COIN_PLURAL = ITEM_METADATA["coin"]["plural"]
COIN_EMOJI = ITEM_METADATA["coin"]["emoji"]
BALL_PLURAL = ITEM_METADATA["ball"]["plural"]
BALL_EMOJI = ITEM_METADATA["ball"]["emoji"]
VOUCHER_SINGULAR = ITEM_METADATA["voucher"]["singular"]
VOUCHER_PLURAL = ITEM_METADATA["voucher"]["plural"]
VOUCHER_EMOJI = ITEM_METADATA["voucher"]["emoji"]
DRINK_SINGULAR = ITEM_METADATA["drink"]["singular"]
DRINK_PLURAL = ITEM_METADATA["drink"]["plural"]
DRINK_EMOJI = ITEM_METADATA["drink"]["emoji"]


class TotcScreenView(BaseCardRosterView):
    def __init__(self, user_id: int, user_cards: list[dict], lineups: dict[int, dict] | None = None,
                 selected_card_id: str | None = None, initial_opponent: dict | None = None,
                 next_rotation_ts: int | None = None, totc_stats: dict | None = None):
        super().__init__(user_id, user_cards, selected_card_id)
        self.selected_lineup_index = 1
        self.lineups = lineups or {}
        self._filtered_cards_cache: list[dict] | None = None
        self._render_boosted_stats: dict | None = None
        self._unpacked_opponent: tuple[dict, list[dict], dict] | None = None
        self._opponent_team_context: dict | None = None
        self._opponent_attachment: discord.File | None = None
        self.next_rotation_ts = next_rotation_ts
        self.totc_stats = totc_stats or {}
        self._set_opponent(initial_opponent or {})
        self.state = "opponent_select"  # States: "opponent_select", "lineup_select", "match_results"
        self.latest_match_result: dict | None = None
        self._match_record_note: str = ""
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int, selected_card_id: str | None = None):
        await reset_totc_periods(user_id)
        user_cards, lineups, (initial_opponent, next_rotation_ts), totc_stats = await asyncio.gather(
            get_user_cards(user_id),
            get_lineups(user_id),
            get_totc_rotation_info(),
            get_user_totc_stats(user_id),
        )

        view = cls(user_id, user_cards, lineups, selected_card_id, initial_opponent, next_rotation_ts, totc_stats)
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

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

    def build_embed(self, target_card: dict | None = None) -> discord.Embed | None:
        # State 1: Opponent Selection (Weekly Top of the Court Opponent)
        if self.state == "opponent_select":
            ctx = self._opponent_team_context

            embed = discord.Embed(
                title=f"{self.current_opponent['emoji']} Top of the Court - {self.current_opponent['name']}",
                description=(
                    f"• **Specialty:** 🎯 {ctx['active_specialty_name']}\n"
                    f"• **Rallies:** ⏱️ {MAX_RALLIES}\n"
                    f"• **Next Opponent:** ⏳ <t:{self.next_rotation_ts}:R>"
                ),
            )

            weekly_points = self.totc_stats.get("totc_weekly_points", 0)
            cleared_count = 0
            next_milestone = None
            earned = {"scout_coins": 0, "practice_balls": 0, "drink_vouchers": 0, "sports_drinks": 0}

            for milestone in MILESTONES:
                if weekly_points >= milestone["points"]:
                    cleared_count += 1
                    for key in earned:
                        earned[key] += milestone["rewards"][key]
                elif next_milestone is None:
                    next_milestone = milestone

            if next_milestone is None:
                progress_value = "All milestones complete! Great work this week."
            else:
                target_pts = next_milestone["points"]
                n_rew = next_milestone["rewards"]
                next_parts = [
                    f"+{n_rew['scout_coins']:,} {COIN_EMOJI}" if n_rew["scout_coins"] > 0 else "",
                    f"+{n_rew['practice_balls']:,} {BALL_EMOJI}" if n_rew["practice_balls"] > 0 else "",
                    f"+{n_rew['drink_vouchers']} {VOUCHER_EMOJI}" if n_rew["drink_vouchers"] > 0 else "",
                    f"+{n_rew['sports_drinks']} {DRINK_EMOJI}" if n_rew["sports_drinks"] > 0 else "",
                ]
                progress_value = (
                    f"Milestones: {cleared_count}/{len(MILESTONES)}\n"
                    f"Next milestone: **{target_pts:,}** pts ({target_pts - weekly_points:,} left)\n"
                    f"Next gain: {' | '.join(p for p in next_parts if p)}"
                )

            reward_lines = [
                f"{COIN_EMOJI} **{earned['scout_coins']:,}** {COIN_PLURAL}",
                f"{BALL_EMOJI} **{earned['practice_balls']:,}** {BALL_PLURAL}",
            ]
            if earned["drink_vouchers"] > 0:
                label = VOUCHER_SINGULAR if earned["drink_vouchers"] == 1 else VOUCHER_PLURAL
                reward_lines.append(f"{VOUCHER_EMOJI} **{earned['drink_vouchers']}** {label}")
            if earned["sports_drinks"] > 0:
                label = DRINK_SINGULAR if earned["sports_drinks"] == 1 else DRINK_PLURAL
                reward_lines.append(f"{DRINK_EMOJI} **{earned['sports_drinks']}** {label}")

            embed.add_field(name="Progress", value=progress_value, inline=True)
            embed.add_field(name="Rewards Earned", value="\n".join(reward_lines), inline=True)

            embed.add_field(
                name="👑 This week's Performance",
                value=(
                    f"**Weekly Points:** {self.totc_stats.get('totc_weekly_points', 0):,}\n"
                    f"**Weekly Best:** {self.totc_stats.get('totc_weekly_best_points', 0):,}\n"
                    f"*Play daily to push your points higher.*"
                ),
                inline=False,
            )

            if self._opponent_attachment:
                embed.set_image(url=f"attachment://{self._opponent_attachment.filename}")

        # State 2: Post-Match Results
        elif self.state == "match_results":
            res = self.latest_match_result
            match_points = sum(res["user_metrics"].values())

            lineup_data = self.lineups.get(self.selected_lineup_index, {})
            user_team_name = lineup_data.get("lineup_name") or DEFAULT_LINEUP_NAME.format(self.selected_lineup_index)

            record_note = getattr(self, "_match_record_note", "")
            score_section = (
                f"🆚 **{user_team_name}** vs **{self.current_opponent['name']}**\n"
                f"👑 **Match Points:** {match_points:,}{record_note}"
            )

            embed = discord.Embed(
                title=f"{self.current_opponent['emoji']} Top of the Court Results",
                description=score_section,
            )

            max_len = 1024
            notice = "\n*(...later rallies skipped)*"
            lines: list[str] = []
            current_len = 0

            for entry in res["match_log"]:
                short_entry = shorten_log_names(entry)

                if current_len + len(short_entry) + len(notice) > max_len:
                    lines.append(notice)
                    break

                lines.append(short_entry)
                current_len += len(short_entry)

            embed.add_field(name="📜 Match Log", value="\n".join(lines), inline=False)

        # State 3: Lineup Selection & Card Preview
        elif self.state == "lineup_select":
            if not target_card:
                return None

            team_data = self.lineups.get(self.selected_lineup_index, {})
            boosted_stats_map = self._render_boosted_stats

            target_slot = next((slot for slot, cid in team_data.items() if cid == target_card["id"]), None)
            card_stats = boosted_stats_map.get(target_slot, target_card["scaled_stats"])
            valid_card_ids = {c["id"] for c in self.user_cards}
            active_lineup_card_ids = {cid for slot in STARTING_SLOTS if (cid := team_data.get(slot)) in valid_card_ids}

            embed = create_card_embed(target_card, extra_stats=card_stats, show_quote=False)
            add_card_metadata_fields(embed, target_card, active_lineup_card_ids=active_lineup_card_ids)

            return embed

        embed.color = discord.Color(int(self.current_opponent["embed_color"], 16))
        return embed

    def _setup_components(self):
        self.clear_items()

        if self.state == "opponent_select":
            weekly_points = self.totc_stats.get("totc_weekly_points", 0)
            best_daily_points = self.totc_stats.get("totc_best_daily_points", 0)
            weekly_best_points = self.totc_stats.get("totc_weekly_best_points", 0)

            can_quick_clear = weekly_points > 0 and best_daily_points < weekly_best_points

            # Row 0: Challenge & Quick Clear buttons
            btn_challenge = discord.ui.Button(label="Challenge", style=discord.ButtonStyle.success, row=0)
            btn_quick_clear = discord.ui.Button(label="Quick Clear", style=discord.ButtonStyle.primary,
                                                emoji="⚡", disabled=not can_quick_clear, row=0)

            btn_challenge.callback = self._handle_challenge
            btn_quick_clear.callback = self._handle_quick_clear

            self.add_item(btn_challenge)
            self.add_item(btn_quick_clear)

            # Row 1: Back button
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=1)
            btn_back.callback = self._handle_back
            self.add_item(btn_back)

        elif self.state == "lineup_select":
            self._filtered_cards_cache, page_cards, max_pages, page_info = self._setup_pagination()
            lineup_names_map = {i: data.get("lineup_name", DEFAULT_LINEUP_NAME.format(i)) for i, data in self.lineups.items()}

            # Row 0: Lineup Selector
            self.add_item(LineupSelectMenu(self.selected_lineup_index, lineup_names_map))

            # Row 1: Cards Dropdown
            self.add_item(CardSelectMenu(page_cards, self.selected_card_id, page_info, row=1))

            # Row 2: Pre-Match Action Buttons (Play & Back to TOTC Menu)
            btn_play_match = discord.ui.Button(label="Play Match", style=discord.ButtonStyle.success, emoji="⚔️", row=2)
            btn_back_totc = discord.ui.Button(label="Back to TOTC Menu", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2)

            btn_play_match.callback = self._handle_play_match
            btn_back_totc.callback = self._handle_back_to_opponent

            self.add_item(btn_play_match)
            self.add_item(btn_back_totc)

        elif self.state == "match_results":
            # Row 0: Post-Match Actions (Play Again & Back to Main Menu)
            btn_play_again = discord.ui.Button(label="Play Again", style=discord.ButtonStyle.success, emoji="⚔️", row=0)
            btn_back_menu = discord.ui.Button(label="Back to Main Menu", style=discord.ButtonStyle.secondary, emoji="⬅️", row=0)

            btn_play_again.callback = self._handle_play_again
            btn_back_menu.callback = self._handle_back

            self.add_item(btn_play_again)
            self.add_item(btn_back_menu)

    async def update_screen(self, interaction: discord.Interaction):
        current_opponent, next_rotation_ts = await get_totc_rotation_info()
        self.next_rotation_ts = next_rotation_ts
        if current_opponent["id"] != self.current_opponent.get("id"):
            self._set_opponent(current_opponent)

        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_back_to_opponent(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await reset_totc_periods(self.user_id)
        self.totc_stats = await get_user_totc_stats(self.user_id)
        self.state = "opponent_select"
        self.selected_card_id = None
        await self.update_screen(interaction)

    async def _handle_challenge(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "lineup_select"
        await self.update_screen(interaction)

    async def _handle_quick_clear(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await reset_totc_periods(self.user_id)
        self.totc_stats = await get_user_totc_stats(self.user_id)
        weekly_best_points = self.totc_stats.get("totc_weekly_best_points", 0)
        await record_totc_match(self.user_id, weekly_best_points)
        await apply_totc_milestone_rewards(self.user_id)
        self.totc_stats = await get_user_totc_stats(self.user_id)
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

        self.latest_match_result = run_match_simulation(user_stats, opponent_stats, totc=True, max_rallies=MAX_RALLIES)

        prev_daily_best = self.totc_stats.get("totc_best_daily_points", 0)
        prev_weekly_best = self.totc_stats.get("totc_weekly_best_points", 0)

        points = int(sum(self.latest_match_result["user_metrics"].values()))
        await record_totc_match(self.user_id, points)
        await apply_totc_milestone_rewards(self.user_id)
        self.totc_stats = await get_user_totc_stats(self.user_id)

        self._match_record_note = ""
        if points > prev_weekly_best:
            self._match_record_note = " *(New Weekly Best!)*"
        elif points > prev_daily_best:
            self._match_record_note = " *(New Daily Best!)*"

        self.state = "match_results"
        self.selected_card_id = None
        await self.update_screen(interaction)

    async def _handle_play_again(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await reset_totc_periods(self.user_id)
        self.totc_stats = await get_user_totc_stats(self.user_id)
        self.state = "opponent_select"
        await self.update_screen(interaction)

    def _set_opponent(self, opponent_data: dict | None):
        self.current_opponent = opponent_data or {}
        built_team = build_preset_team(self.current_opponent)
        lineup, cards_list, slot_to_id = unpack_opponent_team(built_team)
        self._unpacked_opponent = (lineup, cards_list, slot_to_id)
        self._opponent_team_context = calculate_team_context(slot_to_id, cards_list)

        img_file = self.current_opponent.get("image_file")
        self._opponent_attachment = get_banner_file(Path(img_file).stem, category="totc") if img_file else None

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

        if self.state == "opponent_select":
            banner_key = self.current_opponent["name"].strip().lower().replace(" ", "_")
            attachment = get_banner_file(banner_key, category="totc")
            if embed and attachment:
                embed.set_image(url=f"attachment://{attachment.filename}")
            attachments = [attachment] if attachment else []
        elif self.state == "match_results":
            attachments = []
        else:
            attachments = self._get_target_card_attachments(filtered_cards) if embed else []

        return content, embed, attachments