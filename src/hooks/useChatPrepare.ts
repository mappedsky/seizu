import { useContext, useEffect } from 'react';
import { AuthContext } from 'src/auth.context';

/**
 * Asks the server to refresh what a chat turn will need, when chat is opened and
 * each time its tab is shown again. The server skips whatever is recent, and a
 * turn works without this, so a failure is ignored.
 */
export function useChatPrepare(enabled: boolean): void {
  const { accessToken } = useContext(AuthContext);

  useEffect(() => {
    if (!enabled) return undefined;
    const prepare = () => {
      if (document.visibilityState === 'hidden') return;
      const headers: Record<string, string> = { 'X-Seizu-Csrf': '1' };
      if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
      void fetch('/api/v1/chat/prepare', { method: 'POST', headers }).catch(
        () => undefined,
      );
    };
    prepare();
    document.addEventListener('visibilitychange', prepare);
    return () => document.removeEventListener('visibilitychange', prepare);
  }, [enabled, accessToken]);
}
