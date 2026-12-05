/* Claude Code from a PC that can't bring windows forward (the Linux host sends `focus: false`): a
 * waiting session shows a read-only banner over the open app instead of the Show on PC prompt, and
 * the banner goes when the session stops waiting. */
#include "sim_scene.h"
#include <stdio.h>
#include <string.h>

int sim_scene_claude(void)
{
    buddy_stats_t *s = sim_stats();
    s->claude.can_focus = false;
    snprintf(s->claude.activity.items[1].state, sizeof(s->claude.activity.items[1].state), "waiting");
    sim_send();
    if (!sim_open("pc_monitor")) return 1;
    sim_live(1500);
    if (!sim_shows_part(BT(BT_CLAUDE_CODE_NEEDS_YOU)) || sim_shows(BT(BT_SHOW_ON_PC)) || sim_shows(BT(BT_NOT_NOW))) return 2;
    if (!sim_shows_part("Add timer tests")) return 3;  /* on the smallest screen, in the one line */
    sim_save("claude-banner");
    snprintf(s->claude.activity.items[1].state, sizeof(s->claude.activity.items[1].state), "working");
    sim_send();
    sim_live(1500);
    if (sim_shows_part(BT(BT_CLAUDE_CODE_NEEDS_YOU))) return 4;
    sim_save("claude-banner-gone");
    printf("PASS: Claude Code read-only needs-you banner\n");
    return 0;
}
