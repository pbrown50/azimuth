import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { groupOf, groupChats } from "../app/static/js/sidebar.js";
import { greeting, composeForServer, higherLabel } from "../app/static/js/chat.js";

const NOW = new Date(2026, 8, 29, 15, 0).getTime();   // Sep 29 2026, 3 PM local
const DAY = 24 * 60 * 60 * 1000;

describe("sidebar grouping", () => {
  test("buckets timestamps by calendar day", () => {
    assert.equal(groupOf(NOW - 60_000, NOW), "Today");
    assert.equal(groupOf(new Date(2026, 8, 29, 0, 5).getTime(), NOW), "Today");
    assert.equal(groupOf(NOW - DAY, NOW), "Yesterday");
    assert.equal(groupOf(NOW - 5 * DAY, NOW), "Previous 7 days");
    assert.equal(groupOf(NOW - 20 * DAY, NOW), "Previous 30 days");
    assert.equal(groupOf(NOW - 90 * DAY, NOW), "Older");
  });

  test("starred chats come first; empty groups are dropped", () => {
    const chats = [
      { id: "a", title: "Today chat", updatedAt: NOW, starred: false },
      { id: "b", title: "Old starred", updatedAt: NOW - 90 * DAY, starred: true },
      { id: "c", title: "Old chat", updatedAt: NOW - 90 * DAY, starred: false },
    ];
    const groups = groupChats(chats, "", NOW);
    assert.deepEqual(groups.map(([name]) => name), ["Starred", "Today", "Older"]);
    assert.deepEqual(groups[0][1].map((c) => c.id), ["b"]);
  });

  test("search filters by title, case-insensitive", () => {
    const chats = [
      { id: "a", title: "Mission command", updatedAt: NOW },
      { id: "b", title: "CSV parser", updatedAt: NOW },
    ];
    const groups = groupChats(chats, "  MISSION ", NOW);
    assert.deepEqual(groups.flatMap(([, items]) => items.map((c) => c.id)), ["a"]);
    assert.deepEqual(groupChats(chats, "nothing", NOW), []);
  });
});

describe("chat helpers", () => {
  test("greeting follows the time of day", () => {
    assert.equal(greeting("Parker", 8), "Good morning, Parker");
    assert.equal(greeting("Parker", 13), "Good afternoon, Parker");
    assert.equal(greeting("Parker", 20), "Good evening, Parker");
    assert.equal(greeting("Parker", 2), "Good evening, Parker");
  });

  test("labels only escalate", () => {
    assert.equal(higherLabel("unrestricted", "cui"), "cui");
    assert.equal(higherLabel("cui", "official"), "cui");
    assert.equal(higherLabel("pii", "pii"), "pii");
  });

  test("attachments are appended to the message and capped at 8000 chars", () => {
    const msg = { content: "Summarize this", attachments: [{ name: "log.txt", text: "line 1" }] };
    assert.equal(composeForServer(msg), "Summarize this\n\n[Attached file: log.txt]\nline 1");
    const big = { content: "x", attachments: [{ name: "big.txt", text: "y".repeat(10_000) }] };
    assert.equal(composeForServer(big).length, 8000);
    assert.equal(composeForServer({ content: "plain" }), "plain");
  });
});
