import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'

import {
  FONT_SIZE_STORAGE_KEY,
  FONT_STORAGE_KEY,
  THEME_STORAGE_KEY,
  useTheme,
} from '@/hooks/use-theme'

describe('useTheme', () => {
  beforeEach(() => {
    window.localStorage.clear()
    const root = document.documentElement
    root.removeAttribute('data-theme')
    root.removeAttribute('data-font')
    root.removeAttribute('data-font-size')
    root.classList.remove('light', 'dark')
    root.style.removeProperty('--base-size')
  })

  it('defaults to claude theme, claude font, and 14px font size', () => {
    const { result } = renderHook(() => useTheme())

    expect(result.current.mode).toBe('claude')
    expect(result.current.theme).toBe('light')
    expect(result.current.font).toBe('claude')
    expect(result.current.fontSize).toBe('14')

    const root = document.documentElement
    expect(root.getAttribute('data-theme')).toBe('claude')
    expect(root.classList.contains('light')).toBe(true)
    expect(root.classList.contains('dark')).toBe(false)
    expect(root.getAttribute('data-font')).toBe('claude')
    expect(root.getAttribute('data-font-size')).toBe('14')
    expect(root.style.getPropertyValue('--base-size')).toBe('14px')
  })

  it('migrates legacy light/dark/system values from localStorage', () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'dark')
    const { result: darkResult } = renderHook(() => useTheme())
    expect(darkResult.current.mode).toBe('one-dark')
    expect(darkResult.current.theme).toBe('dark')
    expect(document.documentElement.classList.contains('dark')).toBe(true)

    window.localStorage.setItem(THEME_STORAGE_KEY, 'light')
    const { result: lightResult } = renderHook(() => useTheme())
    expect(lightResult.current.mode).toBe('crisp')
    expect(lightResult.current.theme).toBe('light')

    window.localStorage.setItem(THEME_STORAGE_KEY, 'system')
    const { result: systemResult } = renderHook(() => useTheme())
    expect(systemResult.current.mode).toBe('claude')
    expect(systemResult.current.theme).toBe('light')
  })

  it('updates DOM attributes and persists theme, font, and font size changes', () => {
    const { result } = renderHook(() => useTheme())

    act(() => {
      result.current.setMode('catppuccin')
      result.current.setFont('fira')
      result.current.setFontSize('18')
    })

    const root = document.documentElement
    expect(result.current.mode).toBe('catppuccin')
    expect(result.current.theme).toBe('dark')
    expect(root.getAttribute('data-theme')).toBe('catppuccin')
    expect(root.classList.contains('dark')).toBe(true)
    expect(root.classList.contains('light')).toBe(false)
    expect(root.getAttribute('data-font')).toBe('fira')
    expect(root.getAttribute('data-font-size')).toBe('18')
    expect(root.style.getPropertyValue('--base-size')).toBe('18px')

    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('catppuccin')
    expect(window.localStorage.getItem(FONT_STORAGE_KEY)).toBe('fira')
    expect(window.localStorage.getItem(FONT_SIZE_STORAGE_KEY)).toBe('18')
  })
})
