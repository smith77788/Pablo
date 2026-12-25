// Same production-lazy fixture as account navigation; both actual private editors,
// 320/390 px, unsupported and synthetic on-device recognition. No microphone.
process.argv.push('--voice-privacy');
await import('../deploy/scripts/check_accounts_navigation.mjs');
