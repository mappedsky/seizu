import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import CypherGraph from '../CypherGraph';
import * as cypherApi from 'src/hooks/useCypherQuery';

const theme = createTheme();
const run = jest.fn();

function renderWith(
  state: Partial<ReturnType<typeof cypherApi.useLazyCypherQuery>[1]>,
  open?: boolean,
) {
  const full = {
    loading: false,
    error: undefined,
    records: undefined,
    first: undefined,
    warnings: [],
    queryErrors: [],
    tokenExpired: false,
    historyId: null,
    ...state,
  } as unknown as ReturnType<typeof cypherApi.useLazyCypherQuery>[1];
  jest.spyOn(cypherApi, 'useLazyCypherQuery').mockReturnValue([run, full]);
  jest
    .spyOn(cypherApi, 'useLazyHistoryQuery')
    .mockReturnValue([run, full] as unknown as ReturnType<
      typeof cypherApi.useLazyHistoryQuery
    >);
  const onOpenChange = jest.fn();
  render(
    <ThemeProvider theme={theme}>
      <CypherGraph
        cypher="RETURN 1"
        historyTab={
          open === undefined
            ? undefined
            : { open, onOpenChange, content: <p>every run</p> }
        }
      />
    </ThemeProvider>,
  );
  return onOpenChange;
}

describe('CypherGraph history tab', () => {
  afterEach(() => {
    cleanup();
    jest.restoreAllMocks();
  });

  it('is offered beside the results only when given', () => {
    renderWith({ records: [] });
    expect(screen.queryByRole('tab')).toBeNull();
  });

  it.each([
    ['no rows', { records: [] }, /returned no results/],
    ['a rejected query', { queryErrors: ['bad'] }, /Query failed/],
  ])('stays reachable over %s', (_, state, message) => {
    const onOpenChange = renderWith(state, false);
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.getByRole('tab', { selected: true })).toHaveTextContent(
      'Result',
    );
    fireEvent.click(screen.getByRole('tab', { name: 'History' }));
    expect(onOpenChange).toHaveBeenCalledWith(true);
  });

  it('shows the history in place of the result, and goes back to a tab picked', () => {
    const onOpenChange = renderWith({ records: [{ n: 1 }] }, true);
    expect(screen.getByText('every run')).toBeInTheDocument();
    expect(screen.getByRole('tab', { selected: true })).toHaveTextContent(
      'History',
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Raw' }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
