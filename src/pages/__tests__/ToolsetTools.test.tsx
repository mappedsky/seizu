import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import ToolsetTools from 'src/pages/ToolsetTools';
import * as toolsetsApiModule from 'src/hooks/useToolsetsApi';
import * as permissionsModule from 'src/hooks/usePermissions';

jest.mock('src/components/UserDisplay', () => ({
  __esModule: true,
  default: ({ userId }: { userId: string }) => <>{userId}</>,
}));

let mockUseToolsList: jest.SpyInstance;
let spies: jest.SpyInstance[] = [];
const theme = createTheme();

const TOOL: toolsetsApiModule.ToolItem = {
  tool_id: 'recent_cves',
  toolset_id: 'security_tools',
  name: 'Recent CVEs',
  description: 'Find recent CVEs',
  cypher: 'MATCH (c:CVE) RETURN c LIMIT 10',
  parameters: [
    {
      name: 'limit',
      type: 'integer',
      description: 'Limit',
      required: false,
      default: 10,
    },
  ],
  enabled: true,
  current_version: 3,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-02T00:00:00Z',
  created_by: 'alice',
  updated_by: 'bob',
  effective_enabled: true,
  disabled_reason: null,
};

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <MemoryRouter initialEntries={['/app/toolsets/security_tools/tools']}>
      <ThemeProvider theme={theme}>
        <Routes>
          <Route
            path="/app/toolsets/:toolsetId/tools"
            element={<>{children}</>}
          />
          <Route
            path="/app/toolsets/:toolsetId/tools/new"
            element={<div>new tool editor</div>}
          />
          <Route
            path="/app/toolsets/:toolsetId/tools/:toolId/edit"
            element={<div>edit tool editor</div>}
          />
        </Routes>
      </ThemeProvider>
    </MemoryRouter>
  );
}

function ExternalWrapper({ children }: { children: React.ReactNode }) {
  return (
    <MemoryRouter initialEntries={['/app/toolsets/__external_github__/tools']}>
      <ThemeProvider theme={theme}>
        <Routes>
          <Route
            path="/app/toolsets/:toolsetId/tools"
            element={<>{children}</>}
          />
        </Routes>
      </ThemeProvider>
    </MemoryRouter>
  );
}

describe('ToolsetTools', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockUseToolsList = jest
      .spyOn(toolsetsApiModule, 'useToolsList')
      .mockReturnValue({
        tools: [TOOL],
        loading: false,
        error: null,
        refresh: jest.fn(),
      });
    spies = [
      mockUseToolsList,
      jest
        .spyOn(permissionsModule, 'usePermissions')
        .mockReturnValue((permission: string) =>
          permission.startsWith('tools:'),
        ),
      // The external toolset's connection panel reads the caller's
      // permissions; with the chat features off it never fetches.
      jest.spyOn(permissionsModule, 'usePermissionState').mockReturnValue({
        hasPermission: () => false,
        loading: false,
        currentUser: null,
      }),
      jest.spyOn(toolsetsApiModule, 'useToolMutations').mockReturnValue({
        createTool: jest.fn(),
        updateTool: jest.fn(),
        deleteTool: jest.fn(),
      }),
    ];
  });

  afterEach(() => {
    cleanup();
    spies.forEach((spy) => spy.mockRestore());
  });

  it('renders tool update metadata and parameter count columns consistently', () => {
    render(<ToolsetTools />, { wrapper: Wrapper });

    expect(screen.getByText('Parameters')).toBeInTheDocument();
    expect(screen.getByText('Last updated')).toBeInTheDocument();
    expect(screen.getByText('Updated by')).toBeInTheDocument();
    expect(screen.getByText('Recent CVEs')).toBeInTheDocument();
    expect(screen.getByText('v3')).toBeInTheDocument();
    expect(screen.getByText('bob')).toBeInTheDocument();
  });

  it('opens the tool a search result links to, until it is closed', async () => {
    render(
      <MemoryRouter
        initialEntries={[
          {
            pathname: '/app/toolsets/security_tools/tools',
            state: { openId: 'recent_cves' },
          },
        ]}
      >
        <ThemeProvider theme={theme}>
          <Routes>
            <Route
              path="/app/toolsets/:toolsetId/tools"
              element={<ToolsetTools />}
            />
          </Routes>
        </ThemeProvider>
      </MemoryRouter>,
    );
    const dialog = screen.getByRole('dialog');
    expect(
      within(dialog).getByText('MATCH (c:CVE) RETURN c LIMIT 10'),
    ).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
  });

  it('opens the editor page to create a tool', () => {
    render(<ToolsetTools />, { wrapper: Wrapper });

    fireEvent.click(screen.getByRole('button', { name: 'New tool' }));

    expect(screen.getByText('new tool editor')).toBeInTheDocument();
  });

  it('renders external MCP tools as read-only', () => {
    mockUseToolsList.mockReturnValue({
      tools: [
        {
          ...TOOL,
          tool_id: '__external_ext__github__get_file_contents__',
          toolset_id: '__external_github__',
          name: 'get_file_contents',
          current_version: 0,
          created_at: '',
          updated_at: '',
          created_by: '',
          updated_by: null,
        },
      ],
      loading: false,
      error: null,
      refresh: jest.fn(),
    });

    render(<ToolsetTools />, { wrapper: ExternalWrapper });

    expect(screen.getByText('External MCP')).toBeInTheDocument();
    expect(
      screen.getByText('ext__github__get_file_contents'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New tool' })).toBeNull();
  });

  it('shows how to restore a gateway that asked for authentication instead of a placeholder tool', () => {
    mockUseToolsList.mockReturnValue({
      tools: [
        {
          ...TOOL,
          tool_id: '__external_ext__github__seizu_authenticate__',
          toolset_id: '__external_github__',
          name: 'seizu_authenticate',
          description:
            'Check access to external MCP proxy github before using its tools.',
          parameters: [],
        },
      ],
      loading: false,
      error: null,
      refresh: jest.fn(),
    });

    render(<ToolsetTools />, { wrapper: ExternalWrapper });

    expect(
      screen.getByRole('heading', {
        name: 'Seizu cannot authenticate to github',
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText('seizu_authenticate')).toBeNull();
    expect(screen.queryByRole('table')).toBeNull();
  });
});
