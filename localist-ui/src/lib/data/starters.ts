import type { Suggestion } from '$lib/stores/tasks';

// Buttons shown in an empty chat; Tab fills the first one. Each must route
// to its tool by wording alone (backend/tests/agents/test_suggestions.py,
// test_new_chat_starters_route): change both together.
export const STARTERS: Suggestion[] = [
	{ label: 'Daily news brief', instruction: 'Daily news brief' },
	{ label: 'Hacker News front page', instruction: "What's on the Hacker News front page?" },
	{ label: 'List my wiki files', instruction: 'List my wiki files' },
	{ label: 'Setup help', instruction: '/help' }
];
