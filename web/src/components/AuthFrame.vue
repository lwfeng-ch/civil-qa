<script setup>
import { cycleTheme, theme } from '../useTheme'
import CivilMark from './CivilMark.vue'

defineProps({ title: { type: String, required: true }, subtitle: { type: String, default: '' } })
</script>

<template>
  <div class="auth-frame">
    <main class="auth-main">
      <section class="auth-form" aria-labelledby="auth-title">
        <header class="auth-intro">
          <router-link to="/" class="auth-brand"><CivilMark />民法典智能问答</router-link>
          <h1 id="auth-title">{{ title }}</h1>
          <p v-if="subtitle" class="auth-sub">{{ subtitle }}</p>
        </header>
        <slot />
      </section>
      <footer class="auth-foot">
        <router-link to="/">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12H4m6-6-6 6 6 6"/></svg>
          直接咨询
        </router-link>
        <button type="button" @click="cycleTheme">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor" stroke="none"/></svg>
          {{ theme === 'light' ? '切换深色' : '切换浅色' }}
        </button>
      </footer>
    </main>
  </div>
</template>

<style scoped>
.auth-frame {
  min-height: 100vh;
  min-height: 100dvh;
  display: grid;
  place-items: center;
  padding: 32px;
  background: var(--bg-deep);
}
.auth-main { width: min(936px, 100%); min-width: 0; }
.auth-form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.07fr);
  gap: 40px;
  min-width: 0;
  padding: 40px 44px;
  background: var(--panel);
  border-radius: 32px;
}
.auth-brand { display: inline-flex; align-items: center; gap: 10px; font-size: 18px; color: var(--text); font-weight: 500; }
.auth-brand svg { width: 42px; height: 42px; }
.auth-intro h1 { font-size: clamp(30px, 3vw, 38px); letter-spacing: 0; font-weight: 500; margin: 22px 0 14px; }
.auth-sub { color: var(--muted); font-size: 16px; max-width: 21em; line-height: 1.75; text-wrap: pretty; }
.auth-form :deep(form) { min-width: 0; padding-top: 60px; }
.auth-form :deep(.field-group) { margin-bottom: 24px; position: relative; }
.auth-form :deep(.field) {
  position: absolute;
  top: -10px;
  left: 12px;
  padding: 0 5px;
  font-size: 13px;
  line-height: 20px;
  background: var(--panel);
  color: var(--muted);
}
.auth-form :deep(.field-group:focus-within .field) { color: var(--accent); }
.auth-form :deep(.input) { min-height: 56px; padding-inline: 16px; font-size: 16px; }
.auth-form :deep(.input[aria-invalid="true"]) { border-color: var(--bad); }
.auth-form :deep(.field-hint) { padding-inline: 12px; }
.auth-form :deep(.show-password) {
  display: inline-flex;
  min-height: 44px;
  align-items: center;
  gap: 10px;
  margin-top: -14px;
  padding-inline: 3px 12px;
  cursor: pointer;
  color: var(--muted);
  font-size: 14px;
}
.auth-form :deep(.show-password input) { margin: 0; }
.auth-form :deep(.state-err) { margin-block: 12px; }
.auth-form :deep(.auth-actions) {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  margin-top: 30px;
}
.auth-form :deep(.auth-actions a) {
  min-height: 44px;
  padding: 11px 16px;
  font-size: 14px;
  font-weight: 550;
  color: var(--accent);
  border-radius: var(--radius-full);
}
.auth-form :deep(.auth-actions a:hover) { background: var(--panel-2); }
.auth-form :deep(.btn.primary) { min-width: 92px; min-height: 44px; font-size: 14px; padding-inline: 24px; }
.auth-foot { display: flex; justify-content: space-between; align-items: center; margin: 8px 6px 0; }
.auth-foot a, .auth-foot button {
  display: inline-flex;
  gap: 8px;
  align-items: center;
  min-height: 44px;
  padding: 8px 14px;
  color: var(--muted);
  border-radius: var(--radius-full);
  border: 0;
  background: transparent;
  font: 500 14px/1.45 var(--font-sans);
  cursor: pointer;
}
.auth-foot :is(a, button):hover { color: var(--text); background: var(--panel-3); }
.auth-foot svg { width: 18px; height: 18px; stroke: currentColor; stroke-width: 1.8; fill: none; stroke-linecap: round; stroke-linejoin: round; }
@media (max-width: 820px) {
  .auth-main { max-width: 528px; }
  .auth-form { grid-template-columns: minmax(0, 1fr); gap: 36px; padding: 36px; }
  .auth-intro h1 { margin: 18px 0 8px; }
  .auth-form :deep(form) { padding-top: 0; }
  .auth-sub { max-width: none; font-size: 15px; }
}
@media (max-width: 550px) {
  .auth-frame { display: block; padding: 0; background: var(--panel); }
  .auth-main { display: flex; flex-direction: column; min-height: 100vh; min-height: 100dvh; margin: auto; }
  .auth-form { padding: 32px clamp(20px, 6vw, 32px) 20px; border-radius: 0; }
  .auth-brand svg { width: 36px; height: 36px; }
  .auth-form :deep(.auth-actions) { justify-content: space-between; margin-top: 18px; }
  .auth-form :deep(.auth-actions a) { padding-inline: 8px; }
  .auth-foot { margin-top: auto; padding: 12px 0 max(14px, env(safe-area-inset-bottom)); }
}
</style>
