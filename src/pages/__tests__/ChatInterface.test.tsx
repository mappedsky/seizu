import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ChatInterface from 'src/pages/ChatInterface';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import { FeaturesContext, DEFAULT_FEATURES } from 'src/features.context';
import * as usePermissionsModule from 'src/hooks/usePermissions';
import * as useChatHistoryModule from 'src/hooks/useChatHistory';
import * as useChatPrepareModule from 'src/hooks/useChatPrepare';
import * as useChatSessionsModule from 'src/hooks/useChatSessions';
import * as useModelProfilesApiModule from 'src/hooks/useModelProfilesApi';
import * as useConfirmationsApiModule from 'src/hooks/useConfirmationsApi';
import * as useChatElicitationsModule from 'src/hooks/useChatElicitations';
import { Chat, useChat } from '@ai-sdk/react';
import { type ChatOnFinishCallback, type UIMessage } from 'ai';
import { SeizuChatTransport } from 'src/api/chatTransport';

jest.mock('src/hooks/usePermissions', () => ({
  usePermissionState: jest.fn(),
}));

jest.mock('src/hooks/useChatHistory', () => ({
  useChatHistory: jest.fn(),
}));

jest.mock('src/hooks/useChatSessions', () => ({
  useChatSessions: jest.fn(),
}));

jest.mock('src/hooks/useModelProfilesApi', () => ({
  useSelectableModelProfiles: jest.fn(),
}));

jest.mock('src/hooks/useConfirmationsApi', () => ({
  useConfirmationsApi: jest.fn(),
}));

type ChatInitRecord = {
  id?: string;
  transport?: unknown;
  messages?: unknown[];
  onFinish?: ChatOnFinishCallback<UIMessage>;
};

jest.mock('@ai-sdk/react', () => {
  const useChat = jest.fn();
  // The page now calls the Chat instance directly and only renders from what
  // its subscribers report, so the instance has to be the same seam the tests
  // already drive: it delegates to whatever useChat was told to return.
  const helpers = () =>
    (useChat.mock.results.at(-1)?.value ?? {}) as Record<string, never>;
  return {
    useChat,
    Chat: class MockChat {
      static inits: ChatInitRecord[] = [];
      id: string;
      constructor(init: ChatInitRecord) {
        this.id = init?.id ?? 'chat-id';
        MockChat.inits.push(init);
      }
      get messages() {
        return (helpers() as { messages?: unknown[] }).messages ?? [];
      }
      set messages(next: unknown) {
        (helpers() as { setMessages?: (value: unknown) => void }).setMessages?.(
          next,
        );
      }
      get sendMessage() {
        return (helpers() as { sendMessage?: unknown }).sendMessage;
      }
      get stop() {
        return (helpers() as { stop?: unknown }).stop;
      }
      get clearError() {
        return (helpers() as { clearError?: unknown }).clearError;
      }
      resumeStream = (...args: unknown[]) =>
        (
          helpers() as { resumeStream?: (...a: unknown[]) => unknown }
        ).resumeStream?.(...args);
    },
  };
});

const mockUsePermissionState =
  usePermissionsModule.usePermissionState as jest.MockedFunction<
    typeof usePermissionsModule.usePermissionState
  >;
const mockUseChatHistory =
  useChatHistoryModule.useChatHistory as jest.MockedFunction<
    typeof useChatHistoryModule.useChatHistory
  >;
const mockUseChatSessions =
  useChatSessionsModule.useChatSessions as jest.MockedFunction<
    typeof useChatSessionsModule.useChatSessions
  >;
const mockUseSelectableModelProfiles =
  useModelProfilesApiModule.useSelectableModelProfiles as jest.MockedFunction<
    typeof useModelProfilesApiModule.useSelectableModelProfiles
  >;
const mockUseConfirmationsApi =
  useConfirmationsApiModule.useConfirmationsApi as jest.MockedFunction<
    typeof useConfirmationsApiModule.useConfirmationsApi
  >;
const mockUseChat = useChat as jest.MockedFunction<typeof useChat>;

/** The transport the component handed to `useChat` on its last render.
 *
 * Its response parsing is stubbed to a passthrough: jsdom's `Response.body` is
 * not a real `ReadableStream`, and what these tests are about is which requests
 * the transport makes, not the SDK's own parser.
 */
/** The init of the last Chat the component constructed. */
function chatInits(): ChatInitRecord[] {
  return (Chat as unknown as { inits: ChatInitRecord[] }).inits;
}

function chatInit(): ChatInitRecord {
  const init = chatInits().at(-1);
  if (!init) throw new Error('no Chat was constructed');
  return init;
}

/** The (chat id, resume) pair useChat saw on each render.
 *
 * The id lives on the instance the page constructed; resume stays a hook
 * option, because the SDK's resume effect is the hook's, not the instance's.
 */
function subscriptionCalls(): { id?: string; resume?: boolean }[] {
  // Two components subscribe now. Only the one carrying the resume flag is
  // driving reattachment, so the transcript's calls are not answers here.
  return mockUseChat.mock.calls
    .map(([options]) => options as { chat?: { id?: string }; resume?: boolean })
    .filter((options) => options?.resume !== undefined)
    .map((options) => ({ id: options.chat?.id, resume: options.resume }));
}

function activeTransport(): SeizuChatTransport<UIMessage> {
  const init = chatInit();
  if (!init.transport) throw new Error('missing transport');
  const transport = init.transport as SeizuChatTransport<UIMessage>;
  jest
    .spyOn(
      transport as unknown as {
        processResponseStream: (s: unknown) => unknown;
      },
      'processResponseStream',
    )
    .mockImplementation((stream) => stream);
  return transport;
}

/** A transport whose thread the test controls, stubbed the same way
 * `activeTransport` stubs the component's: jsdom's `Response.body` is not a
 * real `ReadableStream`, and these tests are about which requests get made. */
function standaloneTransport(
  threadId: () => string | null,
  onUnresolvedChange: (
    threadId: string,
    unresolved: boolean,
  ) => void = () => {},
) {
  const transport = new SeizuChatTransport<UIMessage>({
    threadId,
    accessToken: () => 'token',
    onStopFailed: () => {},
    onUnresolvedChange,
    admissionBody: () => ({ message: 'Hi' }),
  });
  jest
    .spyOn(
      transport as unknown as {
        processResponseStream: (s: unknown) => unknown;
      },
      'processResponseStream',
    )
    .mockImplementation((stream) => stream);
  return transport;
}

/** Stub `fetch` for the admit-then-attach pair a send makes. */
function mockAdmitThenAttach(turnId = 'turn-42') {
  return jest.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes('/turns') && !url.includes('/stream')) {
      return new Response(
        JSON.stringify({ turn_id: turnId, status: 'created' }),
        {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        },
      );
    }
    return new Response('data: [DONE]\n\n', { status: 200 });
  });
}

function sendArgs(messages: UIMessage[]) {
  return {
    chatId: 'chat-id',
    messageId: messages.at(-1)?.id,
    messages,
    abortSignal: undefined,
    trigger: 'submit-message',
  } as unknown as Parameters<SeizuChatTransport<UIMessage>['sendMessages']>[0];
}
const theme = createTheme();

type ChatRenderOptions = {
  accessToken?: string | null;
  chatEnabled?: boolean;
  elicitationEnabled?: boolean;
  initialPath?: string;
};

// A conversation by default: /app/chat itself is the landing, which opens no
// session at all, so a test about messages has to name the thread it is in.
function chatTree({
  accessToken = 'token-123',
  chatEnabled = true,
  elicitationEnabled = false,
  initialPath = '/app/chat/thread-1',
}: ChatRenderOptions = {}) {
  return (
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthConfigContext.Provider
        value={{
          auth_required: accessToken !== null,
          oidc: null,
          loaded: true,
        }}
      >
        <FeaturesContext.Provider
          value={{
            ...DEFAULT_FEATURES,
            chat: chatEnabled,
            chat_elicitation: elicitationEnabled,
          }}
        >
          <AuthContext.Provider value={{ accessToken, isLoading: false }}>
            <ThemeProvider theme={theme}>
              {/* One route for both paths, as in src/routes.tsx: two would
                  remount the page on the landing -> conversation navigation. */}
              <Routes>
                <Route
                  path="/app/chat/:threadId?"
                  element={<ChatInterface />}
                />
              </Routes>
            </ThemeProvider>
          </AuthContext.Provider>
        </FeaturesContext.Provider>
      </AuthConfigContext.Provider>
    </MemoryRouter>
  );
}

function renderChat(options: ChatRenderOptions = {}) {
  return render(chatTree(options));
}

describe('ChatInterface', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (Chat as unknown as { inits: unknown[] }).inits.length = 0;
    window.localStorage.clear();
    mockUseChatHistory.mockReturnValue(() => Promise.resolve([]));
    mockUseSelectableModelProfiles.mockReturnValue({
      profiles: [],
      defaultProfileId: null,
      loading: false,
      error: null,
      refresh: jest.fn().mockResolvedValue(undefined),
    });
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession: jest.fn(),
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession: jest.fn(),
    });
    mockUseConfirmationsApi.mockReturnValue({
      confirmations: [],
      loading: false,
      error: null,
      fetchConfirmations: jest.fn().mockResolvedValue(undefined),
      getConfirmation: jest.fn(),
      getConfirmationsByBatchId: jest.fn(),
      decideConfirmation: jest.fn(),
    });
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'chat:use',
      loading: false,
      currentUser: null,
    });
    // Its request would otherwise be the first call every fetch stub sees.
    jest
      .spyOn(useChatPrepareModule, 'useChatPrepare')
      .mockImplementation(() => undefined);
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
  });

  afterEach(() => {
    cleanup();
    jest.useRealTimers();
    // Restores every spy, `globalThis.fetch` included. Per-test `mockRestore`
    // is not enough on its own: a failing assertion skips it, and the spy then
    // outlives this file -- which strands other suites in a shared process,
    // with the failure surfacing in whichever file runs next rather than here.
    jest.restoreAllMocks();
  });

  it('persists the active session id and configures the chat stream request body', async () => {
    renderChat();
    await act(async () => {}); // flush the on-mount history fetch

    const threadId = window.localStorage.getItem('seizu:chat:active-session');
    expect(threadId).toBe('thread-1');

    await waitFor(() => {
      expect(mockUseChat).toHaveBeenCalledWith(
        expect.objectContaining({ experimental_throttle: 50 }),
      );
      expect(chatInit()).toEqual(
        expect.objectContaining({
          id: threadId,
          transport: expect.any(Object),
        }),
      );
    });

    const fetchMock = mockAdmitThenAttach();
    await activeTransport().sendMessages(
      sendArgs([
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Hello graph' }],
        },
      ]),
    );

    // Two requests, in order: ask for the turn, then read it.
    const [admitUrl, admitInit] = fetchMock.mock.calls[0] as [
      string,
      RequestInit,
    ];
    expect(admitUrl).toBe(`/api/v1/chat/threads/${threadId}/turns`);
    expect(admitInit.method).toBe('POST');
    expect(admitInit.headers).toEqual(
      expect.objectContaining({
        Authorization: 'Bearer token-123',
        'X-Seizu-Csrf': '1',
      }),
    );
    const body = JSON.parse(String(admitInit.body)) as {
      message: string;
      idempotency_key: string;
      thread_id?: string;
    };
    expect(body.message).toBe('Hello graph');
    // The thread is in the path now, so it has no business in the body too.
    expect(body.thread_id).toBeUndefined();
    expect(body.idempotency_key).toMatch(/^ik_/);

    const [attachUrl] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(attachUrl).toBe('/api/v1/chat/turns/turn-42/stream');
    fetchMock.mockRestore();
  });

  it('uses the latest access token when preparing chat stream requests', async () => {
    const { rerender } = renderChat({ accessToken: 'token-1' });
    await act(async () => {});

    rerender(
      <MemoryRouter initialEntries={['/app/chat']}>
        <AuthConfigContext.Provider
          value={{
            auth_required: true,
            oidc: null,
            loaded: true,
          }}
        >
          <FeaturesContext.Provider value={{ ...DEFAULT_FEATURES, chat: true }}>
            <AuthContext.Provider
              value={{ accessToken: 'token-2', isLoading: false }}
            >
              <ThemeProvider theme={theme}>
                <Routes>
                  <Route path="/app/chat" element={<ChatInterface />} />
                  <Route
                    path="/app/chat/:threadId"
                    element={<ChatInterface />}
                  />
                </Routes>
              </ThemeProvider>
            </AuthContext.Provider>
          </FeaturesContext.Provider>
        </AuthConfigContext.Provider>
      </MemoryRouter>,
    );

    const fetchMock = mockAdmitThenAttach();
    await activeTransport().sendMessages(
      sendArgs([
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Fresh token please' }],
        },
      ]),
    );

    const [, admitInit] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect((admitInit.headers as Record<string, string>).Authorization).toBe(
      'Bearer token-2',
    );
    fetchMock.mockRestore();
  });

  it('shows a disabled message when the chat feature is off', () => {
    const fetchHistory = jest.fn().mockResolvedValue([]);
    mockUseChatHistory.mockReturnValue(fetchHistory);

    renderChat({ chatEnabled: false });

    expect(screen.getByText('Chat is not enabled.')).toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText('Ask Seizu...'),
    ).not.toBeInTheDocument();
    expect(fetchHistory).not.toHaveBeenCalled();
  });

  it('rehydrates persisted history into the chat on mount', async () => {
    const history = [
      {
        id: 'h1',
        role: 'user' as const,
        parts: [{ type: 'text' as const, text: 'Earlier question' }],
      },
      {
        id: 'h2',
        role: 'assistant' as const,
        parts: [{ type: 'text' as const, text: 'Earlier answer' }],
      },
    ];
    const fetchHistory = jest.fn().mockResolvedValue(history);
    mockUseChatHistory.mockReturnValue(fetchHistory);
    const setMessages = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages,
      clearError: jest.fn(),
    });

    renderChat();

    await waitFor(() => {
      expect(fetchHistory).toHaveBeenCalledWith('thread-1');
      expect(setMessages).toHaveBeenCalledTimes(1);
    });
    expect(setMessages).toHaveBeenCalledWith(history);
  });

  it('uses a linked session from the route', async () => {
    renderChat({ initialPath: '/app/chat/thread-1' });

    await waitFor(() => {
      expect(chatInit()).toEqual(expect.objectContaining({ id: 'thread-1' }));
    });
    expect(window.localStorage.getItem('seizu:chat:active-session')).toBe(
      'thread-1',
    );
  });

  it('resumes a confirmation from the linked chat URL once', async () => {
    const sendMessage = jest.fn();
    const touchSession = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession: jest.fn(),
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession,
    });

    renderChat({
      initialPath: '/app/chat/thread-1?resume_confirmation_id=confirm-1',
    });

    await waitFor(() => {
      expect(sendMessage).toHaveBeenCalledWith(
        expect.objectContaining({
          id: 'resume-confirm-1',
          role: 'user',
          metadata: { seizu_hidden: true },
          parts: [],
        }),
        {
          body: { resume_confirmation_id: 'confirm-1' },
        },
      );
    });
    expect(touchSession).toHaveBeenCalledWith('thread-1');
  });

  it('shows an error when resuming an approved confirmation fails', async () => {
    const sendMessage = jest.fn().mockRejectedValue(new Error('resume failed'));
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({
      initialPath: '/app/chat/thread-1?resume_confirmation_id=confirm-1',
    });

    await waitFor(() => {
      expect(
        screen.getByText('Failed to resume the approved confirmation.'),
      ).toBeInTheDocument();
    });
  });

  it('refreshes confirmations once when an approval-required response finishes', async () => {
    const fetchConfirmations = jest.fn().mockResolvedValue(undefined);
    mockUseConfirmationsApi.mockReturnValue({
      confirmations: [],
      loading: false,
      error: null,
      fetchConfirmations,
      getConfirmation: jest.fn(),
      getConfirmationsByBatchId: jest.fn(),
      decideConfirmation: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });

    await waitFor(() => {
      expect(chatInit()).toEqual(expect.objectContaining({ id: 'thread-1' }));
    });

    const chatOptions = chatInit();
    chatOptions?.onFinish?.({
      message: {
        id: 'approval-message',
        role: 'assistant',
        parts: [
          {
            type: 'text',
            text: 'Seizu needs your approval before running this action.',
          },
        ],
      },
      messages: [],
      isAbort: false,
      isDisconnect: false,
      isError: false,
      finishReason: 'stop',
    });

    await waitFor(() => {
      expect(fetchConfirmations).toHaveBeenCalledTimes(1);
    });
  });

  it('resumes an accepted retry despite an earlier denied confirmation', async () => {
    const earlierDeniedConfirmation = {
      confirmation_id: 'confirm-0',
      source: 'chat' as const,
      tool_name: 'reports__delete',
      action: 'delete',
      resource_type: 'report',
      resource_id: 'report-1',
      arguments: {},
      status: 'denied' as const,
      thread_id: 'thread-1',
      created_at: '2026-01-01T00:00:00Z',
      expires_at: '2099-01-01T00:00:00Z',
    };
    const retryConfirmation = {
      ...earlierDeniedConfirmation,
      confirmation_id: 'confirm-1',
      status: 'pending' as const,
    };
    const decideConfirmation = jest
      .fn()
      .mockResolvedValue({ ...retryConfirmation, status: 'approved' });
    const sendMessage = jest.fn();
    mockUseConfirmationsApi.mockReturnValue({
      confirmations: [earlierDeniedConfirmation, retryConfirmation],
      loading: false,
      error: null,
      fetchConfirmations: jest.fn().mockResolvedValue(undefined),
      getConfirmation: jest.fn(),
      getConfirmationsByBatchId: jest.fn(),
      decideConfirmation,
    });
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    fireEvent.click(screen.getByRole('button', { name: /Open confirmations/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Allow' }));

    await waitFor(() =>
      expect(decideConfirmation).toHaveBeenCalledWith('confirm-1', 'approved'),
    );
    expect(sendMessage).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'resume-confirm-1' }),
      { body: { resume_confirmation_id: 'confirm-1' } },
    );
  });

  it('asks for a pending confirmation under the turn that is waiting', async () => {
    const pending = {
      confirmation_id: 'confirm-1',
      source: 'chat' as const,
      tool_name: 'reports__delete',
      action: 'delete',
      resource_type: 'report',
      resource_id: 'report-1',
      arguments: {},
      status: 'pending' as const,
      thread_id: 'thread-1',
      created_at: '2026-01-01T00:00:00Z',
      expires_at: '2099-01-01T00:00:00Z',
    };
    const decideConfirmation = jest
      .fn()
      .mockResolvedValue({ ...pending, status: 'approved' });
    mockUseConfirmationsApi.mockReturnValue({
      confirmations: [pending],
      loading: false,
      error: null,
      fetchConfirmations: jest.fn().mockResolvedValue(undefined),
      getConfirmation: jest.fn(),
      getConfirmationsByBatchId: jest.fn(),
      decideConfirmation,
    });
    mockUseChat.mockReturnValue({
      id: 'thread-1',
      messages: [
        {
          id: 'user-1',
          role: 'user',
          parts: [{ type: 'text', text: 'Delete the old report' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    const card = await screen.findByRole('region', {
      name: 'Approval needed: delete report',
    });
    expect(within(card).getByText('Waiting for your approval')).toBeVisible();
    fireEvent.click(within(card).getByRole('button', { name: 'Allow' }));

    await waitFor(() =>
      expect(decideConfirmation).toHaveBeenCalledWith('confirm-1', 'approved'),
    );
  });

  for (const status of ['pending', 'accepted'] as const) {
    it(`resumes a ${status} elicitation through an ID-only chat command`, async () => {
      const respond = jest.fn().mockResolvedValue(undefined);
      const sendMessage = jest.fn();
      mockUseChat.mockReturnValue({
        id: 'thread-1',
        messages: [
          {
            id: 'user-1',
            role: 'user',
            parts: [{ type: 'text', text: 'Run the tool' }],
          },
        ],
        sendMessage,
        regenerate: jest.fn(),
        stop: jest.fn(),
        resumeStream: jest.fn(),
        addToolResult: jest.fn(),
        addToolOutput: jest.fn(),
        addToolApprovalResponse: jest.fn(),
        status: 'ready',
        error: undefined,
        setMessages: jest.fn(),
        clearError: jest.fn(),
      });
      const item: useChatElicitationsModule.ChatElicitation = {
        elicitation_id: 'input-1',
        group_id: 'group-1',
        thread_id: 'thread-1',
        proxy_name: 'demo',
        tool_name: 'demo__ask',
        kind: 'form',
        message: 'Choose a label',
        status,
        expires_at: '2099-01-01T00:00:00Z',
        requested_schema: {
          properties: { label: { type: 'string', title: 'Label' } },
        },
      };
      const dismiss = jest.fn();
      jest
        .spyOn(useChatElicitationsModule, 'useChatElicitations')
        .mockReturnValue({
          items: [item],
          error: null,
          respond,
          dismiss,
          restore: jest.fn(),
        });
      renderChat({ elicitationEnabled: true });
      const button = await screen.findByRole('button', {
        name: status === 'pending' ? 'Submit' : 'Continue chat',
      });
      if (status === 'pending') {
        fireEvent.change(screen.getByLabelText('Label'), {
          target: { value: 'private answer' },
        });
      }
      fireEvent.click(button);
      await waitFor(
        () =>
          expect(sendMessage).toHaveBeenCalledWith(
            {
              id: 'resume-input-1',
              role: 'user',
              metadata: { seizu_hidden: true },
              parts: [],
            },
            { body: { resume_elicitation_id: 'input-1' } },
          ),
        { timeout: 10_000 },
      );
      // The card closes as the turn is dispatched, not when it finishes.
      expect(dismiss).toHaveBeenCalledWith('input-1');
      if (status === 'pending') {
        expect(respond).toHaveBeenCalledWith('input-1', 'accept', {
          label: 'private answer',
        });
      } else {
        expect(respond).not.toHaveBeenCalled();
      }
      expect(
        mockUseChatSessions.mock.results.at(-1)!.value.touchSession,
      ).toHaveBeenCalledWith('thread-1');
    });
  }

  it('brings the card back when the answer was never delivered', async () => {
    const sendMessage = jest.fn().mockRejectedValue(new Error('offline'));
    mockUseChat.mockReturnValue({
      id: 'thread-1',
      messages: [
        {
          id: 'user-1',
          role: 'user',
          parts: [{ type: 'text', text: 'Run the tool' }],
        },
      ],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
    const restore = jest.fn();
    jest
      .spyOn(useChatElicitationsModule, 'useChatElicitations')
      .mockReturnValue({
        items: [
          {
            elicitation_id: 'input-1',
            group_id: 'group-1',
            thread_id: 'thread-1',
            proxy_name: 'demo',
            tool_name: 'demo__ask',
            kind: 'form',
            message: 'Choose a label',
            status: 'accepted',
            expires_at: '2099-01-01T00:00:00Z',
          },
        ],
        error: null,
        respond: jest.fn(),
        dismiss: jest.fn(),
        restore,
      });
    renderChat({ elicitationEnabled: true });

    fireEvent.click(
      await screen.findByRole('button', { name: 'Continue chat' }),
    );

    // Nothing reached the server, so the answer is still recoverable and the
    // card is the only way back to it.
    await waitFor(() => expect(restore).toHaveBeenCalledWith('input-1'));
    expect(
      await screen.findByText(
        'Could not continue the conversation with that answer. Try again.',
      ),
    ).toBeInTheDocument();
  });

  it('shows a not-found state for a missing linked session', async () => {
    renderChat({ initialPath: '/app/chat/missing-session' });

    expect(
      await screen.findByText('Chat session not found.'),
    ).toBeInTheDocument();
  });

  it('hydrates over a stale local user turn when history has caught up', async () => {
    const history = [
      {
        id: 'h1',
        role: 'user' as const,
        parts: [{ type: 'text' as const, text: 'Earlier question' }],
      },
    ];
    const fetchHistory = jest.fn().mockResolvedValue(history);
    mockUseChatHistory.mockReturnValue(fetchHistory);
    const setMessages = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'local-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Already typing' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages,
      clearError: jest.fn(),
    });

    renderChat();

    await waitFor(() => {
      expect(fetchHistory).toHaveBeenCalled();
      expect(setMessages).toHaveBeenCalledWith(history);
    });
  });

  it('asks for a question instead of opening or minting a session', async () => {
    const createSession = jest.fn();
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession,
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat' });
    await act(async () => {});

    expect(
      screen.getByText('What should we ask the security graph?'),
    ).toBeInTheDocument();
    // Neither the last conversation restored nor an empty one created: the
    // sessions list stays a list of questions that were actually asked.
    expect(createSession).not.toHaveBeenCalled();
    expect(screen.queryByText('Session 1 message')).not.toBeInTheDocument();
  });

  it('admits the turn itself for the landing question, then attaches to it', async () => {
    // Admit-then-attach with the two halves ordered here rather than by React.
    // Routing the first question through the SDK's `sendMessage` meant calling a
    // chat keyed to the session in the same commit that created it, and the
    // question was lost with the session already made.
    // Stateful like the real hook: `createSession` puts the session into the
    // list it returns. Without that the page cannot find the thread the route
    // now names and falls into "session not found", which is not the flow under
    // test and hides whatever it would otherwise have done.
    let sessions: {
      thread_id: string;
      title: string;
      created_at: string;
      updated_at: string;
    }[] = [];
    const createSession = jest.fn().mockImplementation(async () => {
      const session = {
        thread_id: 'thread-new',
        title: '',
        created_at: '2024-01-02T00:00:00+00:00',
        updated_at: '2024-01-02T00:00:00+00:00',
      };
      sessions = [session];
      return session;
    });
    const touchSession = jest.fn();
    mockUseChatSessions.mockImplementation(() => ({
      sessions,
      loading: false,
      error: null,
      createSession,
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession,
    }));
    const resumeStream = jest.fn().mockResolvedValue(undefined);
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream,
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
    const fetchMock = mockAdmitThenAttach('turn-new');
    // A session created here is never hydrated: `applyHistory` replaces the
    // whole message list, so fetching alongside the stream took the answer back
    // off the screen, and making the attach wait for the fetch instead put it
    // behind a request with no error path.
    const fetchHistory = jest.fn().mockResolvedValue([]);
    mockUseChatHistory.mockReturnValue(fetchHistory);

    renderChat({ initialPath: '/app/chat' });
    await act(async () => {});

    fireEvent.change(screen.getByPlaceholderText('Ask Seizu...'), {
      target: { value: 'Which repos are exposed?' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => {
      expect(createSession).toHaveBeenCalled();
    });

    // The question reached the server as the turn's own message...
    await waitFor(() => {
      const admit = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).includes('/threads/thread-new/turns') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(admit).toBeDefined();
      const body = JSON.parse(
        String((admit?.[1] as RequestInit).body),
      ) as Record<string, unknown>;
      expect(body.message).toBe('Which repos are exposed?');
    });

    // ...and the landing is left behind for the conversation it created. Read
    // off the live DOM: `queryByText` matches the detached heading from the
    // previous commit. Asserted before the attach checks below, so those are
    // made from inside the session view rather than while the page is still
    // mid-navigation — where they would pass without proving anything.
    await waitFor(() => {
      expect(document.body.textContent).not.toContain(
        'What should we ask the security graph?',
      );
    });

    // The chat built for the new thread starts with the question in it, and is
    // told to reattach — the same route a reload takes to a running turn.
    await waitFor(() => {
      const built = chatInits()
        .filter((init) => init.id === 'thread-new')
        .at(-1);
      expect(built?.messages).toEqual([
        expect.objectContaining({
          role: 'user',
          parts: [{ type: 'text', text: 'Which repos are exposed?' }],
        }),
      ]);
    });
    const attaching = subscriptionCalls().find(
      (options) => options.id === 'thread-new',
    );
    expect(attaching?.resume).toBe(true);
    // ...and nothing fetches history over the top of the stream.
    expect(fetchHistory).not.toHaveBeenCalledWith('thread-new');
    expect(touchSession).toHaveBeenCalledWith('thread-new');
    fetchMock.mockRestore();
  }, 15_000);

  it('opens the conversation on the session, not on its turn being admitted', async () => {
    // Creating the session is one small write; admitting its turn also starts a
    // workflow. Waiting for both left the question gone from the composer and
    // nothing in its place. The session is all the page needs to be right:
    // the route, the sidebar entry and the question itself.
    let sessions: {
      thread_id: string;
      title: string;
      created_at: string;
      updated_at: string;
    }[] = [];
    const createSession = jest
      .fn()
      .mockImplementation(async (title: string) => {
        const session = {
          thread_id: 'thread-new',
          title,
          created_at: '2024-01-02T00:00:00+00:00',
          updated_at: '2024-01-02T00:00:00+00:00',
        };
        sessions = [session];
        return session;
      });
    mockUseChatSessions.mockImplementation(() => ({
      sessions,
      loading: false,
      error: null,
      createSession,
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession: jest.fn(),
    }));
    mockUseChatHistory.mockReturnValue(jest.fn().mockResolvedValue([]));

    let admit: (value: Response) => void = () => {};
    const admitted = new Promise<Response>((resolve) => {
      admit = resolve;
    });
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes('/turns') && !url.includes('/stream')) return admitted;
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat' });
    await act(async () => {});
    fireEvent.change(screen.getByPlaceholderText('Ask Seizu...'), {
      target: { value: 'Which repos are exposed?' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    // The conversation is on screen, with the question in it, while the
    // admission this test is still holding has answered nothing.
    await waitFor(() => {
      const built = chatInits()
        .filter((init) => init.id === 'thread-new')
        .at(-1);
      expect(built?.messages).toEqual([
        expect.objectContaining({
          role: 'user',
          parts: [{ type: 'text', text: 'Which repos are exposed?' }],
        }),
      ]);
    });
    // Read off the live DOM a commit later: navigation settles after the chat
    // for the new thread is built.
    await waitFor(() => {
      expect(document.body.textContent).not.toContain(
        'What should we ask the security graph?',
      );
    });
    // ...and the sidebar entry is named by the question rather than blank until
    // the turn ends and the auto-title PATCH lands.
    expect(createSession).toHaveBeenCalledWith(
      'Which repos are exposed?',
      null,
      null,
    );

    admit(
      new Response(JSON.stringify({ turn_id: 'turn-new', status: 'created' }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    await act(async () => {});
    fetchMock.mockRestore();
  }, 15_000);

  it('does not reload the session it is leaving on New session', async () => {
    // The route and `activeThreadId` disagree for a commit on the way out.
    // Clearing the thread locally made the URL-sync effect re-adopt the session
    // the route still named, refetch its history and put the conversation back
    // on screen — spinner, old chat, then the landing.
    const fetchHistory = jest.fn().mockResolvedValue([]);
    mockUseChatHistory.mockReturnValue(fetchHistory);

    renderChat();
    await act(async () => {});
    await waitFor(() => {
      expect(fetchHistory).toHaveBeenCalledWith('thread-1');
    });
    const loadsBefore = fetchHistory.mock.calls.length;

    fireEvent.click(screen.getByRole('button', { name: 'New session' }));
    await waitFor(() => {
      expect(
        screen.getByText('What should we ask the security graph?'),
      ).toBeInTheDocument();
    });
    await act(async () => {});
    expect(fetchHistory.mock.calls.length).toBe(loadsBefore);
  });

  it('returns to the landing on New session without creating one', async () => {
    const createSession = jest.fn();
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession,
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'New session' }));
    await waitFor(() => {
      expect(
        screen.getByText('What should we ask the security graph?'),
      ).toBeInTheDocument();
    });
    expect(createSession).not.toHaveBeenCalled();
  });

  it('sends typed input through useChat', async () => {
    const sendMessage = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    fireEvent.change(screen.getByPlaceholderText('Ask Seizu...'), {
      target: { value: 'Map my graph' },
    });
    const sendButton = screen.getByRole('button', { name: 'Send' });
    // In the composer's own control row.
    expect(sendButton.closest('form')).toBe(
      screen.getByPlaceholderText('Ask Seizu...').closest('form'),
    );
    fireEvent.click(sendButton);

    await waitFor(() => {
      expect(sendMessage).toHaveBeenCalledWith({ text: 'Map my graph' });
    });
  });

  it('sends typed input with Enter', async () => {
    const sendMessage = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    const input = screen.getByPlaceholderText('Ask Seizu...');
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Map my graph' } });
      fireEvent.keyDown(input, { key: 'Enter' });
    });

    await waitFor(() => {
      expect(sendMessage).toHaveBeenCalledWith({ text: 'Map my graph' });
    });
  });

  it('keeps Shift+Enter available for multiline input', async () => {
    const sendMessage = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    const input = screen.getByPlaceholderText('Ask Seizu...');
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Line one' } });
      fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    });

    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('renders streamed assistant text parts', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [{ type: 'text', text: 'Streaming response' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {}); // flush the on-mount history fetch

    expect(screen.getByText('Assistant')).toBeInTheDocument();
    expect(screen.getByText('Streaming response')).toBeInTheDocument();
    expect(screen.getByText('Assistant is working...')).toBeInTheDocument();
  });

  it("renders assistant detail data parts in the turn's details block", async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'detail-1',
              data: {
                kind: 'tool',
                title: 'Tool: graph__schema',
                status: 'completed',
                arguments: '{}',
                body: '{"labels":["CVE"]}',
              },
            },
            { type: 'text', text: 'Schema has CVEs.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // The panel is open by default; the rows inside it are not.
    expect(screen.getByText('Details')).toBeInTheDocument();
    expect(screen.getByText('Schema has CVEs.')).toBeInTheDocument();
    expect(screen.getByText('Tool: graph__schema')).toBeVisible();
    expect(screen.queryByText('{}')).not.toBeInTheDocument();
    expect(screen.queryByText('{"labels":["CVE"]}')).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: /Tool: graph__schema/ }),
    );

    await waitFor(
      () => {
        expect(screen.getByText('{}')).toBeVisible();
        expect(screen.getByText('{"labels":["CVE"]}')).toBeVisible();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('settles a parked tool detail onto the outcome its continuation recorded', async () => {
    const detail = (id: string, data: Record<string, unknown>) => ({
      type: 'data-seizu-detail' as const,
      id,
      data,
    });
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'parked-turn',
          role: 'assistant',
          parts: [
            detail('detail-parked', {
              kind: 'tool',
              title: 'Tool: ext__demo__ask',
              status: 'blocked',
              arguments: '{}',
              body: '{"elicitation_ids":["input-1"],"message":"External input requested."}',
              elicitation_ids: ['input-1'],
            }),
            { type: 'text', text: 'Waiting on your answer.' },
          ],
        },
        {
          id: 'resumed-turn',
          role: 'assistant',
          parts: [
            detail('detail-resumed', {
              kind: 'tool',
              title: 'Tool: ext__demo__ask',
              status: 'completed',
              body: 'Finished successfully',
              elicitation_ids: ['input-1'],
              elicitation_resumed: true,
            }),
            { type: 'text', text: 'The tool ran.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // The parked turn's own row, not the continuation's, which stays collapsed.
    fireEvent.click(
      screen.getAllByRole('button', { name: /Tool: ext__demo__ask/ })[0],
    );

    await waitFor(
      () => expect(screen.getByText('Finished successfully')).toBeVisible(),
      { timeout: 10_000 },
    );
    expect(screen.queryByText(/elicitation_ids/)).not.toBeInTheDocument();
  }, 15_000);

  it('follows large detail updates until scrolled up, then resumes at the bottom', async () => {
    const chatResult = (body: string) => ({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant' as const,
          parts: [
            {
              type: 'data-seizu-detail' as const,
              id: 'detail-1',
              data: {
                kind: 'thinking',
                title: 'Model reasoning',
                status: 'running',
                body,
              },
            },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming' as const,
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
    mockUseChat.mockReturnValue(chatResult('Starting'));
    const { rerender } = renderChat();
    await act(async () => {});

    const region = screen
      .getByRole('button', { name: 'Details 1' })
      .closest('.MuiAccordion-root')!
      .querySelector('.MuiAccordionDetails-root')!
      .firstElementChild as HTMLElement;
    let height = 300;
    let top = 0;
    Object.defineProperties(region, {
      clientHeight: { configurable: true, get: () => 300 },
      scrollHeight: { configurable: true, get: () => height },
      scrollTop: {
        configurable: true,
        get: () => top,
        set: (value: number) => {
          top = Math.max(0, Math.min(value, height - 300));
        },
      },
    });
    fireEvent.scroll(region);

    height = 900;
    mockUseChat.mockReturnValue(chatResult('A large chunk of reasoning'));
    rerender(chatTree());
    expect(region.scrollTop).toBe(600);

    region.scrollTop = 100;
    fireEvent.scroll(region);
    height = 1200;
    mockUseChat.mockReturnValue(
      chatResult('More reasoning while reading above'),
    );
    rerender(chatTree());
    expect(region.scrollTop).toBe(100);

    region.scrollTop = 900;
    fireEvent.scroll(region);
    height = 1800;
    mockUseChat.mockReturnValue(chatResult('Following reasoning again'));
    rerender(chatTree());
    expect(region.scrollTop).toBe(1500);
  });

  it("opens a turn's details by default and moves them only on a click", async () => {
    const messages = [
      {
        id: 'assistant-message',
        role: 'assistant' as const,
        parts: [
          {
            type: 'data-seizu-detail' as const,
            id: 'detail-1',
            data: {
              kind: 'tool',
              title: 'Tool: graph__schema',
              status: 'completed',
              arguments: '{}',
              body: '{"labels":["CVE"]}',
            },
          },
          { type: 'text' as const, text: 'Schema has CVEs.' },
        ],
      },
    ];
    const chatResult = (status: 'streaming' | 'ready') => ({
      id: 'chat-id',
      messages,
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status,
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    mockUseChat.mockReturnValue(chatResult('streaming'));
    const { rerender } = renderChat();
    await act(async () => {});

    // Open by default.
    expect(screen.getByRole('button', { name: 'Details 1' })).toHaveAttribute(
      'aria-expanded',
      'true',
    );

    // Nothing but a click moves it: not the turn finishing...
    mockUseChat.mockReturnValue(chatResult('ready'));
    rerender(chatTree());

    await act(async () => {});
    expect(screen.getByRole('button', { name: 'Details 1' })).toHaveAttribute(
      'aria-expanded',
      'true',
    );

    fireEvent.click(screen.getByRole('button', { name: 'Details 1' }));
    expect(screen.getByRole('button', { name: 'Details 1' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );

    // ...and not more of the turn arriving. Nothing reopens a block the user
    // closed; only a click moves it.
    mockUseChat.mockReturnValue(chatResult('streaming'));
    rerender(chatTree());
    await act(async () => {});
    expect(screen.getByRole('button', { name: 'Details 1' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('renders orchestration detail parts (plan/step/verify) in the details block', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'detail-routing',
              data: {
                kind: 'routing',
                title: 'Routing',
                status: 'completed',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-plan',
              data: { kind: 'plan', title: 'Plan', status: 'completed' },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-step',
              data: {
                kind: 'step',
                title: 'Step: gather data',
                status: 'completed',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-verify',
              data: {
                kind: 'verify',
                title: 'Verify: gather data',
                status: 'completed',
              },
            },
            { type: 'text', text: 'Synthesized answer.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // All four orchestration kinds are surfaced (count chip = 4).
    expect(screen.getByText('Synthesized answer.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Details 4' })).toBeVisible();
    await waitFor(
      () => {
        expect(screen.getByText('Routing')).toBeVisible();
        expect(screen.getByText('Plan')).toBeVisible();
        expect(screen.getByText('Step: gather data')).toBeVisible();
        expect(screen.getByText('Verify: gather data')).toBeVisible();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('nests a subagent (with its inner tools) under an orchestrator step', async () => {
    // Orchestrator reload shape: a subagent tool detail carries step_id (nests it
    // under the step) AND children (its inner tool calls). The tree must render two
    // levels deep — step -> subagent -> inner tools — not flatten the inner rows.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'detail-step',
              data: {
                kind: 'step',
                title: 'Step: crunch data',
                status: 'completed',
                step_id: 's1',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'tc-sandbox-1',
              data: {
                kind: 'subagent',
                title: 'Tool: sandbox__delegate',
                status: 'completed',
                step_id: 's1',
                detail_id: 'tc-sandbox-1',
                body: 'done',
                children: [
                  {
                    kind: 'tool',
                    title: 'Sandbox: run_python',
                    status: 'completed',
                    detail_id: 'sandbox-run-python',
                    body: '42',
                  },
                ],
              },
            },
            { type: 'text', text: 'Synthesized answer.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    expect(screen.getByText('Synthesized answer.')).toBeInTheDocument();
    await waitFor(
      () => {
        expect(screen.getByText('Step: crunch data')).toBeVisible();
        expect(screen.getByText('Tool: sandbox__delegate')).toBeVisible();
        // The inner tool (grandchild) is still rendered, not flattened away.
        expect(screen.getByText('Sandbox: run_python')).toBeInTheDocument();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it("files a step's thinking under that step, whatever order it arrives in", async () => {
    // Steps run in parallel, so their thinking interleaves: the thinking of the
    // first step arrives after the second step has already opened, and a
    // verifier thinks about a step after every step has opened. Ownership is
    // step_id, never arrival order.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'detail-step-1',
              data: {
                kind: 'step',
                title: 'Step: alpha',
                status: 'completed',
                step_id: 's1',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-step-2',
              data: {
                kind: 'step',
                title: 'Step: beta',
                status: 'completed',
                step_id: 's2',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-think-1',
              data: {
                kind: 'thinking',
                title: 'Thinking',
                status: 'completed',
                step_id: 's1',
                detail_id: 'detail-think-1',
                body: 'alpha reasoning',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-verify-think',
              data: {
                kind: 'thinking',
                title: 'Thinking: verifying',
                status: 'completed',
                step_id: 's2',
                detail_id: 'detail-verify-think',
                body: 'beta reasoning',
              },
            },
            { type: 'text', text: 'Synthesized answer.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    await waitFor(
      () => {
        expect(screen.getByText('Step: alpha')).toBeVisible();
      },
      { timeout: 10_000 },
    );

    // A DetailTreeRow renders the row and its children inside one wrapper, so
    // the step's wrapper is what must contain its thinking.
    const wrapperFor = (title: string) =>
      screen.getByText(title).closest('.MuiAccordion-root')!.parentElement!;

    // Asserted on the bodies, which are unique: an expanded thinking row labels
    // its own body "Thinking" too, so the title alone matches twice.
    expect(
      within(wrapperFor('Step: alpha')).getByText('alpha reasoning'),
    ).toBeInTheDocument();
    expect(
      within(wrapperFor('Step: alpha')).queryByText('beta reasoning'),
    ).not.toBeInTheDocument();
    expect(
      within(wrapperFor('Step: beta')).getByText('beta reasoning'),
    ).toBeInTheDocument();
    expect(
      within(wrapperFor('Step: beta')).getByText('Thinking: verifying'),
    ).toBeInTheDocument();
  }, 15_000);

  it('expands thinking by default and leaves tool calls closed', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'detail-think',
              data: {
                kind: 'thinking',
                title: 'Thinking',
                status: 'completed',
                detail_id: 'detail-think',
                body: 'weighing the options',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'detail-tool',
              data: {
                kind: 'tool',
                title: 'Tool: graph__schema',
                status: 'completed',
                detail_id: 'detail-tool',
                body: '{"labels":["CVE"]}',
              },
            },
            { type: 'text', text: 'Answer.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // Thinking reads as prose and is why the pane is open; a tool call's value
    // is the one line naming it. (`unmountOnExit` means a closed row has no body
    // in the DOM at all.)
    expect(screen.getByText('weighing the options')).toBeInTheDocument();
    expect(screen.queryByText('{"labels":["CVE"]}')).not.toBeInTheDocument();

    // The rows only enter the accessibility tree once the pane itself is open.
    const thinkingRow = await screen.findByRole(
      'button',
      { name: /Thinking/ },
      { timeout: 10_000 },
    );
    expect(thinkingRow).toHaveAttribute('aria-expanded', 'true');
    expect(
      screen.getByRole('button', { name: /Tool: graph__schema/ }),
    ).toHaveAttribute('aria-expanded', 'false');

    // The user's own choice still wins over the default.
    fireEvent.click(thinkingRow);
    expect(thinkingRow).toHaveAttribute('aria-expanded', 'false');
  }, 15_000);

  it('groups Sandbox: sub-events under their parent Tool: sandbox__delegate entry', async () => {
    // The outer chat agent pre-emits a "running" detail for sandbox__delegate
    // (id="tc-sandbox-1") before the batch runs, then updates it to "completed"
    // after.  Inner sandbox sub-events carry parent_id="tc-sandbox-1" so they
    // are grouped under the outer entry.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            // Outer tool running → completed (same SSE id, last value wins)
            {
              type: 'data-seizu-detail',
              id: 'tc-sandbox-1',
              data: {
                kind: 'tool',
                title: 'Tool: sandbox__delegate',
                status: 'completed',
                detail_id: 'tc-sandbox-1',
                arguments: '{"task":"run some code"}',
                body: 'done',
              },
            },
            // Inner sandbox sub-events (arrive after the running event)
            {
              type: 'data-seizu-detail',
              id: 'sandbox-run-python',
              data: {
                kind: 'tool',
                title: 'Sandbox: run_python',
                status: 'completed',
                detail_id: 'sandbox-run-python',
                parent_id: 'tc-sandbox-1',
                body: 'hello world',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'sandbox-run-bash',
              data: {
                kind: 'tool',
                title: 'Sandbox: run_bash',
                status: 'completed',
                detail_id: 'sandbox-run-bash',
                parent_id: 'tc-sandbox-1',
                body: 'exit 0',
              },
            },
            { type: 'text', text: 'All done.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // The chip shows the raw event count (3); grouping is structural, not counted.
    expect(screen.getByText('All done.')).toBeInTheDocument();
    await waitFor(
      () => {
        expect(screen.getByText('Tool: sandbox__delegate')).toBeVisible();
        // Sandbox sub-events are children of the outer row, not root nodes.
        expect(screen.getByText('Sandbox: run_python')).toBeInTheDocument();
        expect(screen.getByText('Sandbox: run_bash')).toBeInTheDocument();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('deduplicates running+completed events with the same detail_id (upsert semantics)', async () => {
    // The AI SDK appends both the "running" and "completed" events as separate
    // parts when they share the same SSE id.  buildDetailTree must upsert-by-
    // detail_id so the entry transitions in-place (running→completed) without
    // creating a duplicate node or losing its children.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            // D1 running (pre-emitted before the batch)
            {
              type: 'data-seizu-detail',
              id: 'tc-sandbox-1',
              data: {
                kind: 'tool',
                title: 'Tool: sandbox__delegate',
                status: 'running',
                detail_id: 'tc-sandbox-1',
              },
            },
            // Inner tool running then completed (both appended as separate parts)
            {
              type: 'data-seizu-detail',
              id: 'sandbox-run-python',
              data: {
                kind: 'tool',
                title: 'Sandbox: run_python',
                status: 'running',
                detail_id: 'sandbox-run-python',
                parent_id: 'tc-sandbox-1',
              },
            },
            {
              type: 'data-seizu-detail',
              id: 'sandbox-run-python',
              data: {
                kind: 'tool',
                title: 'Sandbox: run_python',
                status: 'completed',
                detail_id: 'sandbox-run-python',
                parent_id: 'tc-sandbox-1',
                body: 'hello world',
              },
            },
            // D1 completed (appended, same detail_id as running)
            {
              type: 'data-seizu-detail',
              id: 'tc-sandbox-1',
              data: {
                kind: 'tool',
                title: 'Tool: sandbox__delegate',
                status: 'completed',
                detail_id: 'tc-sandbox-1',
                arguments: '{"task":"run some code"}',
                body: 'done',
              },
            },
            { type: 'text', text: 'All done.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // 4 raw detail events; chip reflects the raw count.
    expect(screen.getByText('All done.')).toBeInTheDocument();
    await waitFor(
      () => {
        // Upsert collapses running+completed for sandbox__delegate into one node.
        const outerEntries = screen.getAllByText('Tool: sandbox__delegate');
        expect(outerEntries).toHaveLength(1);
        // The single entry should reflect the final "completed" state.
        expect(screen.getByText('Tool: sandbox__delegate')).toBeVisible();
        // The inner tool's running+completed collapse into one child entry.
        expect(screen.getAllByText('Sandbox: run_python')).toHaveLength(1);
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('renders a subagent detail with its inline children nested', async () => {
    // The current (reload-safe) shape: one detail entry of kind "subagent" whose
    // inner tool calls live in `children`. This is what a persisted sandbox turn
    // looks like after a reload — a single part, no sibling rows to reorder/lose.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'data-seizu-detail',
              id: 'tc-sandbox-1',
              data: {
                kind: 'subagent',
                title: 'Tool: sandbox__delegate',
                status: 'completed',
                detail_id: 'tc-sandbox-1',
                arguments: 'task: run some code',
                body: 'all done',
                children: [
                  {
                    kind: 'tool',
                    title: 'Sandbox: run_python',
                    status: 'completed',
                    detail_id: 'sandbox-run-python',
                    body: 'hello world',
                  },
                  {
                    kind: 'tool',
                    title: 'Sandbox: run_bash',
                    status: 'completed',
                    detail_id: 'sandbox-run-bash',
                    body: 'exit 0',
                  },
                ],
              },
            },
            { type: 'text', text: 'All done.' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    expect(screen.getByText('All done.')).toBeInTheDocument();
    // One top-level detail (the subagent section); children are structural.
    await waitFor(
      () => {
        expect(screen.getByText('Tool: sandbox__delegate')).toBeVisible();
        expect(screen.getByText('Sandbox: run_python')).toBeInTheDocument();
        expect(screen.getByText('Sandbox: run_bash')).toBeInTheDocument();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('grows a subagent section in place as inner tool calls stream', async () => {
    // While streaming, the section is re-emitted under one id with a growing
    // children array. The latest frame wins (upsert by detail_id), so the section
    // appears immediately and fills in — it never duplicates or drops children.
    const sectionFrame = (children: unknown[]) => ({
      type: 'data-seizu-detail' as const,
      id: 'tc-sandbox-1',
      data: {
        kind: 'subagent',
        title: 'Tool: sandbox__delegate',
        status: 'running',
        detail_id: 'tc-sandbox-1',
        children,
      },
    });

    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            // The AI SDK may append each re-emitted frame as a separate part; the
            // newest frame (most children) must win after the upsert.
            sectionFrame([
              {
                kind: 'tool',
                title: 'Sandbox: run_python',
                status: 'running',
                detail_id: 'sandbox-run-python',
              },
            ]),
            sectionFrame([
              {
                kind: 'tool',
                title: 'Sandbox: run_python',
                status: 'completed',
                detail_id: 'sandbox-run-python',
                body: 'hello world',
              },
              {
                kind: 'tool',
                title: 'Sandbox: run_bash',
                status: 'running',
                detail_id: 'sandbox-run-bash',
              },
            ]),
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    await waitFor(
      () => {
        // Section present immediately; both children from the latest frame show,
        // and only once (no duplication from the earlier frame).
        expect(screen.getByText('Tool: sandbox__delegate')).toBeVisible();
        expect(screen.getAllByText('Sandbox: run_python')).toHaveLength(1);
        expect(screen.getByText('Sandbox: run_bash')).toBeInTheDocument();
      },
      { timeout: 10_000 },
    );
  }, 15_000);

  it('formats settled blocks as Markdown and leaves the in-progress block plain', async () => {
    // A block followed by a blank line is settled and parsed once; the still-
    // growing final block stays plain text (raw markup) until it settles. This is
    // what keeps streaming incremental — settled blocks never re-parse or flicker.
    const streamedText = ['# Findings', '', '**bold** in progress'].join('\n');
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [{ type: 'text', text: streamedText }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // Settled block parsed into Markdown.
    expect(
      screen.getByRole('heading', { name: 'Findings' }),
    ).toBeInTheDocument();
    // In-progress block stays plain (raw markup visible, no <strong>).
    expect(screen.getByText(/\*\*bold\*\* in progress/)).toBeInTheDocument();
  });

  it('keeps an open code fence in the plain-text tail without mis-parsing it', async () => {
    // A fenced code block that straddles a blank line is still open, so it must
    // stay in the in-progress tail rather than being split into broken blocks.
    const streamedText = ['Intro paragraph.', '', '```python', 'x = 1'].join(
      '\n',
    );
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [{ type: 'text', text: streamedText }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    // The settled prose block renders as Markdown.
    expect(screen.getByText('Intro paragraph.')).toBeInTheDocument();
    // The open fence streams verbatim in the tail (backticks visible).
    expect(screen.getByText(/```python/)).toBeInTheDocument();
  });

  it('renders assistant responses with Markdoc in untrusted URL mode', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'text',
              text: [
                '# Findings',
                '',
                '- **Critical** issue',
                '',
                '<script>alert(1)</script>',
                '',
                '[external app](slack://channel/T01)',
                '',
                '[safe](https://example.com/report)',
              ].join('\n'),
            },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    const { container } = renderChat();
    await act(async () => {});

    expect(
      screen.getByRole('heading', { name: 'Findings', level: 2 }),
    ).toBeInTheDocument();
    expect(screen.getByText('Critical')).toBeInTheDocument();
    expect(container.querySelector('script')).toBeNull();
    expect(screen.getByRole('link', { name: 'external app' })).toHaveAttribute(
      'href',
      '#',
    );
    expect(screen.getByRole('link', { name: 'safe' })).toHaveAttribute(
      'href',
      'https://example.com/report',
    );
  });

  it('copies the unrendered assistant response text', async () => {
    const writeText = jest.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });
    const rawResponse = [
      '# Findings',
      '',
      '- **Critical** issue',
      '',
      '[safe](https://example.com/report)',
    ].join('\n');
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Show findings' }],
        },
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [{ type: 'text', text: rawResponse }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    expect(
      screen.getAllByRole('button', { name: 'Copy assistant response' }),
    ).toHaveLength(1);
    fireEvent.click(
      screen.getByRole('button', { name: 'Copy assistant response' }),
    );

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(rawResponse);
    });
  });

  it('shows persisted timestamps and copies the user message from its hover actions', async () => {
    const writeText = jest.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });
    const asked = '2024-05-05T10:20:00.000Z';
    const answered = '2024-05-05T10:20:30.000Z';
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          metadata: { created_at: asked },
          parts: [{ type: 'text', text: 'Show findings' }],
        },
        {
          id: 'assistant-message',
          role: 'assistant',
          metadata: { created_at: answered },
          parts: [{ type: 'text', text: 'Here they are' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    expect(
      screen.getByText(new Date(asked).toLocaleString()),
    ).toBeInTheDocument();
    expect(
      screen.getByText(new Date(answered).toLocaleString()),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Copy your message' }));

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('Show findings');
    });
  });

  it('leaves a persisted turn from before timestamps existed untimed', async () => {
    // Regression: stamping every untimed message with the browser clock dated
    // every message of every pre-existing conversation to today.
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          metadata: { seizu_persisted: true },
          parts: [{ type: 'text', text: 'Asked last year' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    const actions = screen
      .getByRole('button', { name: 'Copy your message' })
      .closest('[aria-label="User message actions"]');
    expect(actions).not.toBeNull();
    expect(actions?.textContent).not.toContain(
      new Date().getFullYear().toString(),
    );
  });

  it('stamps a live message that has no server timestamp yet', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Just sent' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    const actions = screen
      .getByRole('button', { name: 'Copy your message' })
      .closest('[aria-label="User message actions"]');
    expect(actions).not.toBeNull();
    // Rendered from the browser clock, so assert against today rather than a
    // fixed value.
    expect(actions?.textContent).toContain(
      new Date().toLocaleDateString(undefined, {
        day: 'numeric',
        month: 'numeric',
        year: 'numeric',
      }),
    );
  });

  it('times a streamed answer when its turn ends, not when it began', async () => {
    const began = new Date('2026-03-04T10:00:00Z');
    const broke = new Date('2026-03-04T10:05:00Z');
    const ended = '2026-03-04T10:07:00+00:00';
    const showChat = (
      status: 'streaming' | 'ready',
      metadata?: { created_at: string },
    ) =>
      mockUseChat.mockReturnValue({
        id: 'chat-id',
        messages: [
          {
            id: 'assistant-message',
            role: 'assistant',
            parts: [{ type: 'text', text: 'An answer' }],
            metadata,
          },
        ],
        sendMessage: jest.fn(),
        regenerate: jest.fn(),
        stop: jest.fn(),
        resumeStream: jest.fn(),
        addToolResult: jest.fn(),
        addToolOutput: jest.fn(),
        addToolApprovalResponse: jest.fn(),
        status,
        error: undefined,
        setMessages: jest.fn(),
        clearError: jest.fn(),
      });

    jest.useFakeTimers();
    try {
      jest.setSystemTime(began);
      showChat('streaming');
      const { rerender } = render(chatTree({}));
      await act(async () => {});
      expect(screen.getByText('An answer')).toBeInTheDocument();
      expect(screen.queryByText(began.toLocaleString())).toBeNull();

      // The stream stopped without a closing frame: the browser's clock now.
      jest.setSystemTime(broke);
      showChat('ready');
      rerender(chatTree({}));
      await act(async () => {});
      expect(screen.getByText(broke.toLocaleString())).toBeInTheDocument();

      // A continuation hides the earlier time until it ends.
      showChat('streaming', { created_at: broke.toISOString() });
      rerender(chatTree({}));
      await act(async () => {});
      expect(screen.queryByText(broke.toLocaleString())).toBeNull();

      // The closing frame's time wins over the browser's.
      showChat('ready', { created_at: ended });
      rerender(chatTree({}));
      await act(async () => {});
      expect(
        screen.getByText(new Date(ended).toLocaleString()),
      ).toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });

  it('shows load more on output-limited assistant responses', async () => {
    const sendMessage = jest.fn();
    const touchSession = jest.fn();
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession: jest.fn(),
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession,
    });
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          metadata: { finish_reason: 'length', response_cut_off: true },
          parts: [{ type: 'text', text: 'Partial response' }],
        },
      ],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'Load more response' }));

    expect(touchSession).toHaveBeenCalledWith('thread-1');
    expect(sendMessage).toHaveBeenCalledWith(undefined, {
      body: {
        continue_message_id: 'assistant-message',
        continue_response: true,
      },
    });
  });

  it('renders the continuation divider from Markdoc markup', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Earlier question' }],
        },
        {
          id: 'assistant-message',
          role: 'assistant',
          parts: [
            {
              type: 'text',
              text: 'Partial response\n\n{% continuation /%}\n\n',
            },
            { type: 'text', text: 'continued answer' },
          ],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    expect(screen.getByText('Partial response')).toBeInTheDocument();
    expect(screen.getByText('continued answer')).toBeInTheDocument();
    expect(screen.getByText('...')).toBeInTheDocument();
    expect(screen.queryByText('{% continuation /%}')).not.toBeInTheDocument();
  });

  it('hides load more after a continued response finishes normally', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          metadata: { finish_reason: 'length', response_cut_off: false },
          parts: [{ type: 'text', text: 'Complete stitched response' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    expect(
      screen.queryByRole('button', { name: 'Load more response' }),
    ).not.toBeInTheDocument();
  });

  it('hides load more after the conversation has moved on', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          metadata: { finish_reason: 'length', response_cut_off: true },
          parts: [{ type: 'text', text: 'Partial response' }],
        },
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Different follow-up' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    expect(screen.getByText('Partial response')).toBeInTheDocument();
    expect(screen.getByText('Different follow-up')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Load more response' }),
    ).not.toBeInTheDocument();
  });

  it('hides the continue button immediately after it is clicked', async () => {
    const sendMessage = jest.fn().mockResolvedValue(undefined);
    const touchSession = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'assistant-message',
          role: 'assistant',
          metadata: { finish_reason: 'length', response_cut_off: true },
          parts: [
            {
              type: 'text',
              text: 'Partial response',
            },
          ],
        },
      ],
      sendMessage,
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession: jest.fn(),
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession,
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', { name: 'Load more response' }),
      );
    });
    await waitFor(() => {
      expect(
        screen.queryByRole('button', { name: 'Load more response' }),
      ).not.toBeInTheDocument();
    });
    expect(sendMessage).toHaveBeenCalledWith(undefined, {
      body: {
        continue_message_id: 'assistant-message',
        continue_response: true,
      },
    });
  });

  it('shows an assistant working indicator before assistant text arrives', async () => {
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        {
          id: 'user-message',
          role: 'user',
          parts: [{ type: 'text', text: 'Run the overview' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'submitted',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat();
    await act(async () => {});

    expect(screen.getByText('Assistant is working...')).toBeInTheDocument();
  });

  describe('before the answer has any text', () => {
    const question = {
      id: 'user-message',
      role: 'user',
      parts: [{ type: 'text', text: 'Run the overview' }],
    };
    const detail = {
      type: 'data-detail',
      data: { kind: 'tool', title: 'Tool: graph__query', status: 'running' },
    };
    const chatWith = (parts: unknown[], status: 'streaming' | 'ready') =>
      ({
        id: 'chat-id',
        messages: [
          question,
          { id: 'assistant-message', role: 'assistant', parts },
        ],
        sendMessage: jest.fn(),
        regenerate: jest.fn(),
        stop: jest.fn(),
        resumeStream: jest.fn(),
        addToolResult: jest.fn(),
        addToolOutput: jest.fn(),
        addToolApprovalResponse: jest.fn(),
        status,
        error: undefined,
        setMessages: jest.fn(),
        clearError: jest.fn(),
      }) as unknown as ReturnType<typeof useChat>;
    const expectNoAnswer = () => {
      expect(screen.queryByText('...')).not.toBeInTheDocument();
      expect(
        screen.queryByLabelText('Assistant response actions'),
      ).not.toBeInTheDocument();
    };

    it.each([
      ['no parts', []],
      ['an empty text part', [{ type: 'text', text: '' }]],
    ])('shows only the working indicator for %s', async (_name, parts) => {
      mockUseChat.mockReturnValue(chatWith(parts, 'streaming'));
      renderChat();
      await act(async () => {});

      expectNoAnswer();
      expect(screen.queryByText('Assistant')).not.toBeInTheDocument();
      expect(screen.getByText('Assistant is working...')).toBeInTheDocument();
    });

    it('shows details without an answer body or its actions', async () => {
      mockUseChat.mockReturnValue(chatWith([detail], 'streaming'));
      renderChat();
      await act(async () => {});

      expectNoAnswer();
      expect(screen.getByText('Assistant')).toBeInTheDocument();
      expect(screen.getByText('Details')).toBeInTheDocument();
    });

    it('shows the answer and its actions once text arrives', async () => {
      mockUseChat.mockReturnValue(
        chatWith([detail, { type: 'text', text: 'Four' }], 'streaming'),
      );
      renderChat();
      await act(async () => {});

      expect(screen.getByText('Four')).toBeInTheDocument();
      expect(
        screen.getByLabelText('Assistant response actions'),
      ).toBeInTheDocument();
    });

    it('leaves no empty response when a turn is stopped first', async () => {
      mockUseChat.mockReturnValue(chatWith([], 'ready'));
      renderChat();
      await act(async () => {});

      expectNoAnswer();
      expect(screen.queryByText('Assistant')).not.toBeInTheDocument();
    });
  });

  it('hides the bypass confirmations toggle without the permission', async () => {
    renderChat();
    await act(async () => {});

    fireEvent.click(
      screen.getByRole('button', { name: /^Open confirmations/ }),
    );
    expect(
      screen.queryByRole('switch', { name: 'Bypass confirmations' }),
    ).not.toBeInTheDocument();
  });

  it('shows the bypass confirmations toggle, default off, with the permission', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) =>
        permission === 'chat:use' || permission === 'chat:bypass_permissions',
      loading: false,
      currentUser: null,
    });

    renderChat();
    await act(async () => {});

    // A setting of the confirmations panel, not of the composer.
    expect(
      screen.queryByRole('switch', { name: 'Bypass confirmations' }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', { name: /^Open confirmations/ }),
    );
    const toggle = screen.getByRole('switch', { name: 'Bypass confirmations' });
    expect(toggle).not.toBeChecked();
    expect(
      screen.getByPlaceholderText('Ask Seizu...').closest('form'),
    ).not.toBe(toggle.closest('form'));

    // Turning it on asks first; declining leaves it off.
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Keep asking' }));
    expect(toggle).not.toBeChecked();
    expect(
      screen.queryByRole('button', { name: /Turn off bypass/, hidden: true }),
    ).not.toBeInTheDocument();

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('button', { name: 'Turn on bypass' }));
    expect(toggle).toBeChecked();
    expect(
      // hidden: the page is aria-hidden until the dialog finishes closing.
      screen.getByRole('button', {
        name: 'Collapse confirmations',
        hidden: true,
      }),
    ).toBeInTheDocument();
  });

  it('shows bypass in the composer, turns it off there, and asks only once', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) =>
        permission === 'chat:use' || permission === 'chat:bypass_permissions',
      loading: false,
      currentUser: null,
    });

    renderChat();
    await act(async () => {});

    fireEvent.click(
      screen.getByRole('button', { name: /^Open confirmations/ }),
    );
    const toggle = screen.getByRole('switch', { name: 'Bypass confirmations' });
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('button', { name: 'Turn on bypass' }));

    const composer = screen
      .getByPlaceholderText('Ask Seizu...')
      .closest('form')!;
    const chip = within(composer).getByRole('button', {
      name: 'Bypass on. Turn off bypass',
      hidden: true,
    });
    fireEvent.click(chip);
    expect(toggle).not.toBeChecked();
    expect(
      within(composer).queryByRole('button', {
        name: /Turn off bypass/,
        hidden: true,
      }),
    ).not.toBeInTheDocument();

    // Acknowledged once in this visit, so turning it back on does not ask:
    // asking would leave the switch off until answered.
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();
  });

  it('offers the bypass confirmations toggle on the new-session landing', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) =>
        permission === 'chat:use' || permission === 'chat:bypass_permissions',
      loading: false,
      currentUser: null,
    });

    renderChat({ initialPath: '/app/chat' });
    await act(async () => {});

    fireEvent.click(
      screen.getByRole('button', { name: /^Open confirmations/ }),
    );
    expect(
      screen.getByRole('switch', { name: 'Bypass confirmations' }),
    ).not.toBeChecked();
  });
  it('reattaches only once the real thread id is known, not to the placeholder', async () => {
    // useChat's resume effect depends on the flag, not on the chat id, so a
    // hardcoded `true` would fire once against the placeholder id and never
    // again — reload recovery would silently do nothing.
    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    const calls = subscriptionCalls();
    const placeholderCalls = calls.filter((c) => c.id === '__pending__');
    const realCalls = calls.filter((c) => c.id === 'thread-1');

    // The placeholder must never resume; the real thread must end up resuming.
    // Early real-thread renders legitimately carry false while history loads —
    // see the hydration test below — so this asserts where it settles, not
    // every intermediate value.
    expect(realCalls.length).toBeGreaterThan(0);
    expect(placeholderCalls.every((c) => c.resume === false)).toBe(true);
    expect(realCalls.at(-1)?.resume).toBe(true);
  });

  it('waits for history before reattaching, so hydration cannot overwrite it', async () => {
    // History is fetched concurrently. Resuming first lets the replay start
    // building the assistant message into an empty chat, and applyHistory then
    // overwrites it once the history it fetched turns out to be longer.
    let releaseHistory: (messages: never[]) => void = () => {};
    mockUseChatHistory.mockReturnValue(
      () =>
        new Promise((resolve) => {
          releaseHistory = resolve as (messages: never[]) => void;
        }),
    );

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    const resumeWhileLoading = subscriptionCalls().filter(
      (c) => c.id === 'thread-1',
    );
    expect(resumeWhileLoading.length).toBeGreaterThan(0);
    expect(resumeWhileLoading.every((c) => c.resume === false)).toBe(true);

    await act(async () => {
      releaseHistory([]);
    });

    const after = subscriptionCalls().filter((c) => c.id === 'thread-1');
    expect(after.at(-1)?.resume).toBe(true);
  });

  it('tells the server to stop the turn, not just the reader', async () => {
    // The turn runs beside the request now, so closing the stream on its own
    // leaves it generating and able to run the actions it had queued. This one
    // learns the turn by reattaching -- the reloaded-client path, where the id
    // was never handed to this tab at admission.
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        if (String(input).endsWith('/turns/active')) {
          return new Response(
            JSON.stringify({ turn_id: 'turn-42', status: 'existing' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (String(input).endsWith('/stream')) {
          return new Response('data: [DONE]\n\n', { status: 200 });
        }
        return new Response(null, { status: 204 });
      });
    const stop = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        {
          id: 'a1',
          role: 'assistant',
          parts: [{ type: 'text', text: 'Working' }],
        },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop,
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'streaming',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    await activeTransport().reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );
    fetchMock.mockClear();

    fireEvent.click(screen.getByRole('button', { name: /stop/i }));
    await act(async () => {});

    // Addressed at the turn being watched, not at the thread: this request can
    // be retried, and by then the thread may be running a different turn.
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/chat/turns/turn-42/cancel',
      expect.objectContaining({ method: 'POST', keepalive: true }),
    );
    expect(stop).toHaveBeenCalled();
    fetchMock.mockRestore();
  });

  it.each([
    [409, 'This conversation already has a turn in progress'],
    [404, 'This conversation is no longer available'],
    [503, 'Could not start this turn; please try again'],
  ])('reports a refused admission distinctly (%i)', async (status, message) => {
    // The server distinguishes these and only one is worth retrying, so a
    // single "something went wrong" would tell the user the wrong thing.
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response('{}', { status }));

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    await expect(
      activeTransport().sendMessages(
        sendArgs([
          { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow(message);
    fetchMock.mockRestore();
  });

  it('can stop a turn as soon as it has been sent', async () => {
    // Stop is enabled from `submitted`, before any frame arrives. Admission is
    // what closes that window: the id comes back from the send itself, so the
    // whole period the button is live is a period it can act on.
    const fetchMock = mockAdmitThenAttach('turn-77');
    const stop = jest.fn();
    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop,
      resumeStream: jest.fn(),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'submitted',
      error: undefined,
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    // Drive the send the way the SDK does; nothing has streamed yet.
    await activeTransport().sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    fetchMock.mockClear();
    fireEvent.click(screen.getByRole('button', { name: /stop/i }));
    await act(async () => {});

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/chat/turns/turn-77/cancel',
      expect.objectContaining({ method: 'POST' }),
    );
    fetchMock.mockRestore();
  });

  it('stops a turn admitted while Stop was already pressed', async () => {
    // The window the previous design could not express: Stop is live from
    // `submitted`, so it can be pressed before admission answers. Aborting the
    // admission does not un-admit it -- the server may already have started the
    // turn -- so the intent has to be held and applied once there is an id.
    let releaseAdmission: (() => void) | null = null;
    const calls: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        calls.push(url);
        if (url.endsWith('/turns')) {
          await new Promise<void>((resolve) => {
            releaseAdmission = resolve;
          });
          return new Response(
            JSON.stringify({ turn_id: 'turn-slow', status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (url.endsWith('/stream')) {
          return new Response('data: [DONE]\n\n', { status: 200 });
        }
        return new Response(null, { status: 204 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    const transport = activeTransport();

    const sending = transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );
    await act(async () => {});

    // Stop, while the turn still has no id anywhere. Not awaited on the
    // deferred path -- the cancel it asks for cannot happen until admission
    // answers, which this test has not released yet.
    void transport.requestStop();
    expect(calls.some((url) => url.includes('/cancel'))).toBe(false);

    await act(async () => {
      releaseAdmission?.();
      await sending;
    });

    expect(calls).toContain('/api/v1/chat/turns/turn-slow/cancel');
    fetchMock.mockRestore();
  });

  it('retries an ambiguous admission itself, with the same key', async () => {
    // A 503 means the turn may already have been admitted, and the server's
    // repair path is reachable only by asking again with the same key. Waiting
    // for the user to resend does not work: their next message gets a new id,
    // so a new key, which admits nothing and is told the thread is busy.
    const keys: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/turns')) {
          keys.push(
            (JSON.parse(String(init?.body)) as { idempotency_key: string })
              .idempotency_key,
          );
          if (keys.length === 1) {
            return new Response('{}', { status: 503 });
          }
          return new Response(
            JSON.stringify({ turn_id: 'turn-repaired', status: 'existing' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    await activeTransport().sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
    expect(
      fetchMock.mock.calls.some(
        ([url]) => String(url) === '/api/v1/chat/turns/turn-repaired/stream',
      ),
    ).toBe(true);
    fetchMock.mockRestore();
  });

  it('does not retry a decision the server already made', async () => {
    // 409 and 404 are answers, not ambiguity. Repeating them just asks the
    // same question again.
    const attempts: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        if (String(input).includes('/turns')) attempts.push(String(input));
        return new Response('{}', { status: 409 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    await expect(
      activeTransport().sendMessages(
        sendArgs([
          { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow('already has a turn in progress');

    expect(attempts).toHaveLength(1);
    fetchMock.mockRestore();
  });

  it('reports a deferred stop that the server refused', async () => {
    // The stop is recorded before the turn has an id, so it is carried out
    // later -- by which point `requestStop` has returned and throwing from the
    // send would be swallowed by the SDK as an expected abort. The warning is
    // the only channel left, and this is the exact race the deferral exists
    // for, so it is the one that must not fail silently.
    let releaseAdmission: (() => void) | null = null;
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith('/turns')) {
          await new Promise<void>((resolve) => {
            releaseAdmission = resolve;
          });
          return new Response(
            JSON.stringify({ turn_id: 'turn-x', status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (url.endsWith('/cancel')) return new Response(null, { status: 500 });
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    const transport = activeTransport();

    const sending = transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );
    await act(async () => {});
    await transport.requestStop();

    await act(async () => {
      releaseAdmission?.();
      await sending;
    });

    expect(
      await screen.findByText(/may still be running/i),
    ).toBeInTheDocument();
    fetchMock.mockRestore();
  });

  it("keeps each thread's turn stoppable independently", async () => {
    // The transport outlives any one conversation and the sidebar can switch
    // mid-turn, so its state has to be keyed by thread. Built directly here
    // because the component binds `threadId` to whatever is on screen, and the
    // bug is precisely about a second conversation existing.
    let thread = 'thread-1';
    const stops: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith('/cancel')) {
          stops.push(url);
          return new Response(null, { status: 204 });
        }
        if (url.endsWith('/turns/active')) {
          // The conversation switched to has nothing running.
          return new Response(null, { status: 204 });
        }
        if (url.includes('/turns') && !url.includes('/stream')) {
          return new Response(
            JSON.stringify({ turn_id: `turn-${thread}`, status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    const transport = standaloneTransport(() => thread);

    await transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    // Switch away, and reattach in a conversation that is idle.
    thread = 'thread-2';
    await transport.reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );
    // Nothing running here, so there is nothing to stop.
    await transport.requestStop();
    expect(stops).toEqual([]);

    // Back to the first, whose turn is still running.
    thread = 'thread-1';
    await transport.requestStop();
    expect(stops).toEqual(['/api/v1/chat/turns/turn-thread-1/cancel']);
    fetchMock.mockRestore();
  });

  it('keeps a turn admitted while the reattach probe was in flight', async () => {
    // The landing's first question sends on the same commit that keys the chat
    // to the session it just created, so the SDK's reattach probe and that send
    // overlap. The probe asked before the turn existed; its 204 describes a
    // moment that has passed, and acting on it erased the record of the turn the
    // send had just admitted — no id left to attach to, stop or recover, which
    // reads as a session where nothing ever started.
    let releaseProbe: () => void = () => {};
    const probeAnswered = new Promise<void>((resolve) => {
      releaseProbe = resolve;
    });
    const stops: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes('/turns/active')) {
          await probeAnswered;
          return new Response(null, { status: 204 });
        }
        if (url.includes('/cancel')) {
          stops.push(url);
          return new Response(null, { status: 200 });
        }
        if (url.includes('/turns') && !url.includes('/stream')) {
          return new Response(
            JSON.stringify({ turn_id: 'turn-1', status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    const transport = standaloneTransport(() => 'thread-1');
    const reconnect = transport.reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );
    await transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );
    releaseProbe();
    await reconnect;

    await transport.requestStop();
    expect(stops).toEqual(['/api/v1/chat/turns/turn-1/cancel']);
    fetchMock.mockRestore();
  });

  it('clears the turn that ended, not whichever thread started last', async () => {
    // The case a single "currently streaming" slot cannot express: A is still
    // streaming when B starts, and A finishes *afterwards*. Anything that
    // records only the latest stream attributes A's completion to B and
    // silently disarms Stop for the turn the user is watching.
    let thread = 'thread-1';
    const stops: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith('/cancel')) {
          stops.push(url);
          return new Response(null, { status: 204 });
        }
        if (url.includes('/turns') && !url.includes('/stream')) {
          return new Response(
            JSON.stringify({ turn_id: `turn-${thread}`, status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    const transport = standaloneTransport(() => thread);

    await transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );
    // The user switches and starts a second turn while the first still runs.
    thread = 'thread-2';
    await transport.sendMessages(
      sendArgs([
        { id: 'u2', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    // Now the *first* one finishes, named by its own turn.
    transport.clearFinishedTurn('turn-thread-1');

    // thread-2's turn is untouched and still stoppable.
    await transport.requestStop();
    expect(stops).toEqual(['/api/v1/chat/turns/turn-thread-2/cancel']);

    // thread-1's is the one that was forgotten.
    thread = 'thread-1';
    await transport.requestStop();
    expect(stops).toEqual(['/api/v1/chat/turns/turn-thread-2/cancel']);
    fetchMock.mockRestore();
  });

  it('clears a finished turn through the id carried in message metadata', async () => {
    // Exercise the component callback, not just the transport helper: the
    // server emits this metadata on the opening frame and the SDK gives the
    // completed message back to onFinish.
    const fetchMock = mockAdmitThenAttach('turn-finished');
    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    const transport = activeTransport();
    await transport.sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    const chatOptions = chatInit();
    await act(async () => {
      chatOptions?.onFinish?.({
        message: {
          id: 'assistant-1',
          role: 'assistant',
          parts: [],
          metadata: { turn_id: 'turn-finished' },
        },
        messages: [],
        isAbort: false,
        isDisconnect: false,
        isError: false,
        finishReason: 'stop',
      });
    });

    fetchMock.mockClear();
    await transport.requestStop();
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock.mockRestore();
  });

  it('offers a Retry that replays the unresolved send under its own key', async () => {
    // The repair path is only reachable with the original key and body, and
    // typing the message again mints a new key -- so without an explicit retry
    // the preserved key is unreachable and the turn stays stranded.
    const bodies: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input, init) => {
        const url = String(input);
        if (url.includes('/turns') && !url.includes('/stream')) {
          bodies.push(String(init?.body));
          if (bodies.length <= 3) return new Response('{}', { status: 503 });
          return new Response(
            JSON.stringify({ turn_id: 'turn-repaired', status: 'existing' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    mockUseChat.mockReturnValue({
      id: 'chat-id',
      messages: [
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ],
      sendMessage: jest.fn(),
      regenerate: jest.fn(),
      stop: jest.fn(),
      resumeStream: jest.fn().mockResolvedValue(undefined),
      addToolResult: jest.fn(),
      addToolOutput: jest.fn(),
      addToolApprovalResponse: jest.fn(),
      status: 'ready',
      error: new Error('Could not start this turn; please try again'),
      setMessages: jest.fn(),
      clearError: jest.fn(),
    });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});

    // A send whose outcome was never established.
    await expect(
      activeTransport().sendMessages(
        sendArgs([
          { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow();

    // The banner now offers recovery, and taking it replays the same request.
    const retry = await screen.findByRole('button', { name: /retry/i });
    await act(async () => {
      fireEvent.click(retry);
    });

    expect(bodies).toHaveLength(4);
    const keys = bodies.map(
      (b) => (JSON.parse(b) as { idempotency_key: string }).idempotency_key,
    );
    expect(new Set(keys).size).toBe(1);
    // Recovery repeats the same logical request under the same key.
    expect(new Set(bodies).size).toBe(1);
    fetchMock.mockRestore();
  });

  it('keeps Retry visible after switching away from an unresolved thread', async () => {
    // The SDK chat -- including its error -- is recreated per thread, while the
    // transport deliberately retains an unresolved key. Recovery therefore has
    // to render from that retained state rather than from the transient error.
    mockUseChatSessions.mockReturnValue({
      sessions: [
        {
          thread_id: 'thread-1',
          title: 'Session 1',
          created_at: '2024-01-01T00:00:00+00:00',
          updated_at: '2024-01-01T00:00:00+00:00',
        },
        {
          thread_id: 'thread-2',
          title: 'Session 2',
          created_at: '2024-01-02T00:00:00+00:00',
          updated_at: '2024-01-02T00:00:00+00:00',
        },
      ],
      loading: false,
      error: null,
      createSession: jest.fn(),
      getSession: jest.fn().mockResolvedValue(null),
      updateSession: jest.fn(),
      deleteSession: jest.fn(),
      touchSession: jest.fn(),
    });
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response('{}', { status: 503 }));

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    await expect(
      activeTransport().sendMessages(
        sendArgs([
          { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow();

    // No SDK error was supplied by the mock, yet unresolved state alone makes
    // the repair reachable.
    expect(
      await screen.findByRole('button', { name: /^retry$/i }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText('Session 2'));
    await waitFor(() => {
      expect(
        screen.queryByRole('button', { name: /^retry$/i }),
      ).not.toBeInTheDocument();
    });
    fireEvent.click(screen.getByText('Session 1'));
    expect(
      await screen.findByRole('button', { name: /^retry$/i }),
    ).toBeInTheDocument();
    fetchMock.mockRestore();
  });

  it('keeps the key when every admission attempt was ambiguous', async () => {
    // A turn may exist server-side after a 503, and its key is the only route
    // back to it. Dropping the key strands that turn until its lease lapses --
    // exactly what the repair path exists to prevent.
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response('{}', { status: 503 }));

    const unresolved: boolean[] = [];
    const transport = standaloneTransport(
      () => 'thread-1',
      (_threadId, value) => unresolved.push(value),
    );

    await expect(
      transport.sendMessages(
        sendArgs([
          { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow();

    expect(unresolved.at(-1)).toBe(true);
    // A decision, by contrast, spends the key.
    fetchMock.mockResolvedValue(new Response('{}', { status: 409 }));
    await expect(
      transport.sendMessages(
        sendArgs([
          { id: 'u2', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
        ]),
      ),
    ).rejects.toThrow();
    expect(unresolved.at(-1)).toBe(false);
    fetchMock.mockRestore();
  });

  it('retries an expired admission once under a fresh key', async () => {
    // Expiry is a definitive terminal outcome, not an ambiguous 503: the old
    // key can only resolve to the expired turn, so repairing it forever would
    // never start the user's message. The logical send gets one fresh key.
    const keys: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/turns')) {
          keys.push(
            (JSON.parse(String(init?.body)) as { idempotency_key: string })
              .idempotency_key,
          );
          if (keys.length === 1) {
            return new Response('{}', {
              status: 503,
              headers: { 'X-Seizu-Chat-Admission': 'expired' },
            });
          }
          return new Response(
            JSON.stringify({ turn_id: 'turn-fresh', status: 'created' }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    await activeTransport().sendMessages(
      sendArgs([
        { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
      ]),
    );

    expect(keys).toHaveLength(2);
    expect(keys[1]).not.toBe(keys[0]);
    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe(
      '/api/v1/chat/turns/turn-fresh/stream',
    );
    fetchMock.mockRestore();
  });

  it('gives admission its own deadline so a hung response cannot pin a send', async () => {
    // The SDK's abort signal is deliberately not used for admission, so without
    // a deadline of its own a response that never arrives blocks the retry loop
    // and any stop waiting on a turn id.
    jest.useFakeTimers();
    try {
      const seen: AbortSignal[] = [];
      const fetchMock = jest
        .spyOn(globalThis, 'fetch')
        .mockImplementation(async (_input, init) => {
          if (init?.signal) seen.push(init.signal);
          return new Response('{}', { status: 409 });
        });

      renderChat({ initialPath: '/app/chat/thread-1' });
      await act(async () => {});

      await expect(
        activeTransport().sendMessages(
          sendArgs([
            { id: 'u1', role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
          ]),
        ),
      ).rejects.toThrow();

      expect(seen).toHaveLength(1);
      expect(seen[0]).toBeInstanceOf(AbortSignal);
      fetchMock.mockRestore();
    } finally {
      jest.useRealTimers();
    }
  });

  it('reuses one idempotency key across sends of the same message', async () => {
    // The server promises that repeating a request resolves to the turn it
    // already admitted. A fresh key per attempt puts that out of reach: the
    // repeat admits a *second* turn instead of recovering the first.
    const keys: string[] = [];
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/turns')) {
          keys.push(
            (JSON.parse(String(init?.body)) as { idempotency_key: string })
              .idempotency_key,
          );
          return new Response('{}', { status: 503 });
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    const transport = activeTransport();
    const message = [
      {
        id: 'u1',
        role: 'user' as const,
        parts: [{ type: 'text' as const, text: 'Hi' }],
      },
    ];

    await expect(transport.sendMessages(sendArgs(message))).rejects.toThrow();
    await expect(transport.sendMessages(sendArgs(message))).rejects.toThrow();

    // Every attempt, internal retries included, carries one key.
    expect(keys.length).toBeGreaterThan(1);
    expect(new Set(keys).size).toBe(1);
    fetchMock.mockRestore();
  });

  it('surfaces a stop the server refused instead of looking successful', async () => {
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith('/turns/active')) {
          return new Response(
            JSON.stringify({ turn_id: 'turn-42', status: 'existing' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (url.endsWith('/cancel')) return new Response(null, { status: 403 });
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    const transport = activeTransport();
    await transport.reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );

    await expect(transport.requestStop()).rejects.toThrow('403');
    fetchMock.mockRestore();
  });

  it('resolves the running turn before reattaching to it', async () => {
    // A reloaded client has a thread but no turn id -- it never saw the
    // admission -- and the SDK's own reconnect would be an unauthenticated GET
    // at a URL that no longer identifies anything.
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        if (String(input).endsWith('/turns/active')) {
          return new Response(
            JSON.stringify({ turn_id: 'turn-99', status: 'existing' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response('data: [DONE]\n\n', { status: 200 });
      });

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    fetchMock.mockClear();

    await activeTransport().reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );

    const [activeUrl, activeInit] = fetchMock.mock.calls[0] as [
      string,
      RequestInit,
    ];
    expect(activeUrl).toBe('/api/v1/chat/threads/thread-1/turns/active');
    expect(activeInit.headers).toEqual(
      expect.objectContaining({ Authorization: 'Bearer token-123' }),
    );
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      '/api/v1/chat/turns/turn-99/stream',
    );
    fetchMock.mockRestore();
  });

  it('reports no running turn rather than attaching to nothing', async () => {
    // 204 is how the server says the thread is idle; the SDK maps a null return
    // to "nothing to resume".
    const fetchMock = jest
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response(null, { status: 204 }));

    renderChat({ initialPath: '/app/chat/thread-1' });
    await act(async () => {});
    fetchMock.mockClear();

    const result = await activeTransport().reconnectToStream(
      {} as unknown as Parameters<
        SeizuChatTransport<UIMessage>['reconnectToStream']
      >[0],
    );

    expect(result).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    fetchMock.mockRestore();
  });

  it('drops the partial reply before resuming after a dropped connection', async () => {
    // The replay starts at the turn's first frame and text-start pushes a fresh
    // part, so keeping the partial message would render the answer twice.
    //
    // The page resolves the updater against the instance before assigning, so
    // what the seam sees is the trimmed list rather than the function.
    const trimmedFor = async (messages: UIMessage[]) => {
      const setMessages = jest.fn();
      const resumeStream = jest.fn().mockResolvedValue(undefined);
      mockUseChat.mockReturnValue({
        id: 'chat-id',
        messages,
        sendMessage: jest.fn(),
        regenerate: jest.fn(),
        stop: jest.fn(),
        resumeStream,
        addToolResult: jest.fn(),
        addToolOutput: jest.fn(),
        addToolApprovalResponse: jest.fn(),
        status: 'ready',
        error: undefined,
        setMessages,
        clearError: jest.fn(),
      });

      renderChat({ initialPath: '/app/chat/thread-1' });
      await act(async () => {});

      const chatOptions = chatInit();
      await act(async () => {
        chatOptions?.onFinish?.({
          message: { id: 'partial', role: 'assistant', parts: [] },
          messages: [],
          isAbort: false,
          isDisconnect: true,
          isError: true,
          finishReason: undefined,
        });
      });

      expect(resumeStream).toHaveBeenCalled();
      const trimmed = setMessages.mock.calls.at(-1)?.[0] as UIMessage[];
      cleanup();
      return trimmed;
    };

    expect(
      await trimmedFor([
        { id: 'user-1', role: 'user', parts: [] },
        { id: 'partial', role: 'assistant', parts: [] },
      ]),
    ).toEqual([{ id: 'user-1', role: 'user', parts: [] }]);
    // A turn that dropped before any assistant text arrived has nothing to trim.
    expect(
      await trimmedFor([{ id: 'user-1', role: 'user', parts: [] }]),
    ).toEqual([{ id: 'user-1', role: 'user', parts: [] }]);
  });
});
