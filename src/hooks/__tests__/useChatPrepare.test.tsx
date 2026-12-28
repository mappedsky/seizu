import { cleanup, fireEvent, renderHook } from '@testing-library/react';
import { type ReactNode } from 'react';
import { AuthContext } from 'src/auth.context';
import { useChatPrepare } from 'src/hooks/useChatPrepare';

const wrapper = ({ children }: { children: ReactNode }) => (
  <AuthContext.Provider
    value={
      { accessToken: 'token' } as unknown as React.ContextType<
        typeof AuthContext
      >
    }
  >
    {children}
  </AuthContext.Provider>
);

describe('useChatPrepare', () => {
  let fetchMock: jest.SpyInstance;

  beforeEach(() => {
    fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockRejectedValue(new Error('offline'));
  });

  afterEach(() => {
    cleanup();
    fetchMock.mockRestore();
  });

  it('asks when chat opens and when its tab is shown again', () => {
    const { unmount } = renderHook(() => useChatPrepare(true), { wrapper });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/chat/prepare');
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({
      'X-Seizu-Csrf': '1',
      Authorization: 'Bearer token',
    });

    fireEvent(document, new Event('visibilitychange'));
    expect(fetchMock).toHaveBeenCalledTimes(2);

    unmount();
    fireEvent(document, new Event('visibilitychange'));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('asks nothing until chat is usable', () => {
    renderHook(() => useChatPrepare(false), { wrapper });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
