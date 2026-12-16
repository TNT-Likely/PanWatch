import { useState, useEffect } from 'react'

export type ThemePreset =
  | 'claude'
  | 'crisp'
  | 'solarized-light'
  | 'nord'
  | 'one-dark'
  | 'catppuccin'

export type FontPreset =
  | 'claude'
  | 'sans'
  | 'mono'
  | 'fira'
  | 'source'
  | 'serif'

export type FontSizePreset = '12' | '13' | '14' | '15' | '16' | '18'

/** 实际生效的明暗基础主题。 */
export type Theme = 'light' | 'dark'
/** 兼容既有引用：当前主题预设即 ThemePreset。 */
export type ThemeMode = ThemePreset

export const THEME_STORAGE_KEY = 'panwatch-theme'
export const FONT_STORAGE_KEY = 'panwatch-font'
export const FONT_SIZE_STORAGE_KEY = 'panwatch-font-size'

export const DARK_THEMES = new Set<ThemePreset>(['nord', 'one-dark', 'catppuccin'])

export interface ThemePresetOption {
  value: ThemePreset
  isDark: boolean
  swatch: string
  accent: string
}

export const THEME_PRESETS: readonly ThemePresetOption[] = [
  { value: 'claude', isDark: false, swatch: '#faf8f2', accent: '#b85232' },
  { value: 'crisp', isDark: false, swatch: '#f4f7fb', accent: '#1d4ed8' },
  { value: 'solarized-light', isDark: false, swatch: '#fdf6e3', accent: '#1668a5' },
  { value: 'nord', isDark: true, swatch: '#262b35', accent: '#88c0d0' },
  { value: 'one-dark', isDark: true, swatch: '#21252b', accent: '#61afef' },
  { value: 'catppuccin', isDark: true, swatch: '#181825', accent: '#cba6f7' },
]

export const FONT_PRESETS: readonly FontPreset[] = [
  'claude',
  'sans',
  'mono',
  'fira',
  'source',
  'serif',
]

export const FONT_SIZE_PRESETS: readonly FontSizePreset[] = [
  '12',
  '13',
  '14',
  '15',
  '16',
  '18',
]

const THEME_SET = new Set<string>(THEME_PRESETS.map(item => item.value))
const FONT_SET = new Set<string>(FONT_PRESETS)
const FONT_SIZE_SET = new Set<string>(FONT_SIZE_PRESETS)

export function isDarkTheme(preset: ThemePreset): boolean {
  return DARK_THEMES.has(preset)
}

export function normalizeThemePreset(raw: string | null): ThemePreset {
  if (raw === 'light') return 'crisp'
  if (raw === 'dark') return 'one-dark'
  if (raw === 'system') return 'claude'
  if (raw && THEME_SET.has(raw)) return raw as ThemePreset
  return 'claude'
}

export function normalizeFontPreset(raw: string | null): FontPreset {
  if (raw && FONT_SET.has(raw)) return raw as FontPreset
  return 'claude'
}

export function normalizeFontSizePreset(raw: string | null): FontSizePreset {
  if (raw && FONT_SIZE_SET.has(raw)) return raw as FontSizePreset
  return '14'
}

export function useTheme() {
  const [mode, setModeState] = useState<ThemePreset>(() =>
    normalizeThemePreset(typeof window !== 'undefined' ? localStorage.getItem(THEME_STORAGE_KEY) : null),
  )
  const [font, setFontState] = useState<FontPreset>(() =>
    normalizeFontPreset(typeof window !== 'undefined' ? localStorage.getItem(FONT_STORAGE_KEY) : null),
  )
  const [fontSize, setFontSizeState] = useState<FontSizePreset>(() =>
    normalizeFontSizePreset(typeof window !== 'undefined' ? localStorage.getItem(FONT_SIZE_STORAGE_KEY) : null),
  )

  const setMode = (next: ThemePreset | ((prev: ThemePreset) => ThemePreset)) => {
    setModeState(prev => normalizeThemePreset(typeof next === 'function' ? next(prev) : next))
  }

  const setFont = (next: FontPreset | ((prev: FontPreset) => FontPreset)) => {
    setFontState(prev => normalizeFontPreset(typeof next === 'function' ? next(prev) : next))
  }

  const setFontSize = (next: FontSizePreset | ((prev: FontSizePreset) => FontSizePreset)) => {
    setFontSizeState(prev => normalizeFontSizePreset(typeof next === 'function' ? next(prev) : next))
  }

  const theme: Theme = isDarkTheme(mode) ? 'dark' : 'light'

  useEffect(() => {
    const root = document.documentElement
    root.setAttribute('data-theme', mode)
    root.classList.remove('light', 'dark')
    root.classList.add(theme)
    localStorage.setItem(THEME_STORAGE_KEY, mode)
  }, [theme, mode])

  useEffect(() => {
    const root = document.documentElement
    root.setAttribute('data-font', font)
    localStorage.setItem(FONT_STORAGE_KEY, font)
  }, [font])

  useEffect(() => {
    const root = document.documentElement
    root.setAttribute('data-font-size', fontSize)
    root.style.setProperty('--base-size', `${fontSize}px`)
    localStorage.setItem(FONT_SIZE_STORAGE_KEY, fontSize)
  }, [fontSize])

  // 兼容旧调用：在亮/暗间切换
  const toggleTheme = () => setMode(prev => (isDarkTheme(prev) ? 'claude' : 'one-dark'))

  return {
    theme,
    mode,
    setMode,
    font,
    setFont,
    fontSize,
    setFontSize,
    toggleTheme,
  }
}
