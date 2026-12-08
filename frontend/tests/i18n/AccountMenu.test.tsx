import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import AccountMenu from '@/components/AccountMenu'
import { changeLocale, LOCALE_STORAGE_KEY } from '@/i18n'

vi.mock('@/hooks/use-avatar', () => ({
  useAvatar: () => null,
}))

describe('AccountMenu preferences and language switcher', () => {
  beforeAll(() => {
    if (!Element.prototype.hasPointerCapture) {
      Element.prototype.hasPointerCapture = () => false
    }
    if (!Element.prototype.setPointerCapture) {
      Element.prototype.setPointerCapture = () => {}
    }
    if (!Element.prototype.releasePointerCapture) {
      Element.prototype.releasePointerCapture = () => {}
    }
    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = () => {}
    }
  })

  beforeEach(async () => {
    window.localStorage.clear()
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: vi.fn().mockReturnValue({ matches: false }),
    })
    await changeLocale('zh-CN')
  })

  it('switches theme, font, font size and locale from the avatar menu', async () => {
    const user = userEvent.setup()
    const setMode = vi.fn()
    const setFont = vi.fn()
    const setFontSize = vi.fn()
    render(
      <MemoryRouter>
        <AccountMenu
          navItems={[]}
          mode="claude"
          onSetMode={setMode}
          font="claude"
          onSetFont={setFont}
          fontSize="14"
          onSetFontSize={setFontSize}
          onOpenSelfCheck={vi.fn()}
        />
      </MemoryRouter>,
    )

    await user.click(screen.getByRole('button', { name: '账户与设置' }))

    const themeTrigger = screen.getByRole('combobox', { name: '护眼主题' })
    const fontTrigger = screen.getByRole('combobox', { name: '界面字体' })
    const sizeTrigger = screen.getByRole('combobox', { name: '全局字号' })

    expect(themeTrigger.textContent).toContain('Claude 暖纸风')
    expect(fontTrigger.textContent).toContain('Claude 混排')
    expect(sizeTrigger.textContent).toContain('14px（标准）')

    await user.click(themeTrigger)
    await user.click(screen.getByRole('option', { name: 'VS Code One Dark' }))
    expect(setMode).toHaveBeenCalledWith('one-dark')

    await user.click(fontTrigger)
    await user.click(screen.getByRole('option', { name: '编程等宽' }))
    expect(setFont).toHaveBeenCalledWith('mono')

    await user.click(sizeTrigger)
    await user.click(screen.getByRole('option', { name: '16px（大字）' }))
    expect(setFontSize).toHaveBeenCalledWith('16')

    const language = within(screen.getByRole('group', { name: '界面语言' }))
    await user.click(language.getByRole('button', { name: 'English' }))

    expect(document.documentElement.lang).toBe('en-US')
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('en-US')
    expect(screen.getByRole('button', { name: 'English' }).getAttribute('aria-pressed')).toBe('true')
    await user.keyboard('{Escape}')
    const opener = screen.getByRole('button', { name: 'Account and settings' })
    expect(opener.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(opener)

    await user.click(opener)
    expect(screen.queryByRole('button', { name: 'Phones & devices' })).toBeNull()
  })
})
