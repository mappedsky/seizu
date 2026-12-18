import { useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import CheckIcon from '@mui/icons-material/Check';
import BlockIcon from '@mui/icons-material/Block';
import SyncIcon from '@mui/icons-material/Sync';
import ListPageHeader from 'src/components/ListPageHeader';
import ListViewState from 'src/components/ListViewState';
import PageTitle from 'src/components/PageTitle';
import UserDisplay from 'src/components/UserDisplay';
import { useFeature } from 'src/features.context';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  type GraphSyncDataset,
  useGraphSyncMutations,
  useGraphSyncStatus,
} from 'src/hooks/useGraphSyncApi';
import { pageContentSx } from 'src/theme/layout';
import { fontFamilyMono } from 'src/theme/typography';

function formatInterval(seconds: number): string {
  if (seconds % 3600 === 0) {
    const hours = seconds / 3600;
    return hours === 1 ? 'hour' : `${hours} hours`;
  }
  if (seconds % 60 === 0) return `${seconds / 60} minutes`;
  return `${seconds} seconds`;
}

function FieldList({ title, items }: { title: string; items: string[] }) {
  return (
    <Box sx={{ flex: 1, minWidth: 0 }}>
      <Typography variant="subtitle2" gutterBottom>
        {title}
      </Typography>
      <Box component="ul" sx={{ m: 0, pl: 2.5 }}>
        {items.map((item) => (
          <Typography component="li" variant="body2" key={item}>
            {item}
          </Typography>
        ))}
      </Box>
    </Box>
  );
}

interface DatasetCardProps {
  dataset: GraphSyncDataset;
  canWrite: boolean;
  busy: boolean;
  onEnable: () => void;
  onDisable: () => void;
  onReconcile: () => void;
}

function DatasetCard({
  dataset,
  canWrite,
  busy,
  onEnable,
  onDisable,
  onReconcile,
}: DatasetCardProps) {
  return (
    <Paper variant="outlined" sx={{ p: 3 }}>
      <Stack
        direction={{ xs: 'column', sm: 'row' }}
        spacing={2}
        sx={{
          alignItems: { sm: 'flex-start' },
          justifyContent: 'space-between',
        }}
      >
        <Box sx={{ minWidth: 0 }}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <Typography variant="h6" component="h2">
              {dataset.title}
            </Typography>
            <Chip
              size="small"
              label={
                dataset.enabled
                  ? 'Syncing'
                  : dataset.purge_pending
                    ? 'Purge pending'
                    : 'Off'
              }
              color={
                dataset.enabled
                  ? 'primary'
                  : dataset.purge_pending
                    ? 'warning'
                    : 'default'
              }
              variant={
                dataset.enabled || dataset.purge_pending ? 'filled' : 'outlined'
              }
            />
          </Stack>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
            {dataset.description}
          </Typography>
        </Box>
        {canWrite ? (
          <Stack direction="row" spacing={1} sx={{ flexShrink: 0 }}>
            {dataset.enabled ? (
              <>
                <Button
                  size="small"
                  startIcon={<SyncIcon />}
                  onClick={onReconcile}
                  disabled={busy}
                >
                  Resync
                </Button>
                <Button
                  size="small"
                  color="warning"
                  variant="outlined"
                  startIcon={<BlockIcon />}
                  onClick={onDisable}
                  disabled={busy}
                >
                  Disable
                </Button>
              </>
            ) : (
              <Button
                size="small"
                variant="contained"
                startIcon={<CheckIcon />}
                onClick={onEnable}
                disabled={busy}
              >
                Enable
              </Button>
            )}
          </Stack>
        ) : null}
      </Stack>

      <Stack direction={{ xs: 'column', md: 'row' }} spacing={3} sx={{ mt: 2 }}>
        <FieldList title="Synced" items={dataset.synced} />
        <FieldList title="Never synced" items={dataset.never_synced} />
      </Stack>

      <Stack
        direction="row"
        spacing={3}
        useFlexGap
        sx={{ mt: 2, flexWrap: 'wrap', color: 'text.secondary' }}
      >
        <Typography variant="body2">
          Labels:{' '}
          <Box component="span" sx={{ fontFamily: fontFamilyMono }}>
            {dataset.labels.join(', ')}
          </Box>
        </Typography>
        <Typography variant="body2">
          Search requires{' '}
          <Box component="span" sx={{ fontFamily: fontFamilyMono }}>
            {dataset.read_permission}
          </Box>
        </Typography>
        {dataset.node_count != null ? (
          <Typography variant="body2">
            {dataset.node_count} synced at the last full check
          </Typography>
        ) : null}
        {dataset.last_reconciled_at ? (
          <Typography variant="body2">
            Last reconciled{' '}
            {new Date(dataset.last_reconciled_at).toLocaleString()}
          </Typography>
        ) : null}
        {dataset.enabled && dataset.acknowledged_by ? (
          <Typography variant="body2" component="div">
            Enabled by <UserDisplay userId={dataset.acknowledged_by} />
            {dataset.acknowledged_at
              ? ` on ${new Date(dataset.acknowledged_at).toLocaleString()}`
              : ''}
          </Typography>
        ) : null}
      </Stack>
      {dataset.last_error ? (
        <Alert severity="error" sx={{ mt: 2 }}>
          The last reconcile failed: {dataset.last_error}
        </Alert>
      ) : null}
    </Paper>
  );
}

interface PendingChange {
  dataset: GraphSyncDataset;
  enable: boolean;
}

export default function GraphSync() {
  const featureEnabled = useFeature('graph_sync');
  const { hasPermission, loading: permissionsLoading } = usePermissionState();
  const canRead = featureEnabled && hasPermission('graph_sync:read');
  const canWrite = canRead && hasPermission('graph_sync:write');
  const { status, loading, error, refresh } = useGraphSyncStatus(canRead);
  const mutations = useGraphSyncMutations();
  const [pending, setPending] = useState<PendingChange | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [busyDataset, setBusyDataset] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const openChange = (dataset: GraphSyncDataset, enable: boolean) => {
    setPending({ dataset, enable });
    setAcknowledged(false);
    setSaveError(null);
  };

  const confirmChange = async () => {
    if (!pending) return;
    setSaving(true);
    setSaveError(null);
    try {
      await mutations.setEnabled(
        pending.dataset.dataset,
        pending.enable,
        pending.enable && acknowledged,
      );
      setNotice(
        pending.enable
          ? `${pending.dataset.title} will be copied into the graph on the next sync pass.`
          : `${pending.dataset.title} is queued for removal from the graph. It shows as purge pending until a sync pass confirms the removal.`,
      );
      setPending(null);
      refresh();
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setSaving(false);
    }
  };

  const reconcile = async (dataset: GraphSyncDataset) => {
    setBusyDataset(dataset.dataset);
    setNotice(null);
    try {
      await mutations.reconcile(dataset.dataset);
      setNotice(`${dataset.title} will be resynced on the next sync pass.`);
      refresh();
    } catch (reason) {
      setNotice(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusyDataset(null);
    }
  };

  const readers = status?.graph_readers ?? [];

  return (
    <Box sx={pageContentSx}>
      <PageTitle>Graph sync | Seizu</PageTitle>
      <ListPageHeader title="Graph sync" />
      <ListViewState
        loading={permissionsLoading || (canRead && loading && !status)}
        error={error}
        errorMessage="Failed to load graph sync"
      >
        {!featureEnabled ? (
          <Typography>Graph sync is not enabled on this deployment.</Typography>
        ) : !canRead ? (
          <Typography>You do not have access to graph sync.</Typography>
        ) : status ? (
          <Stack spacing={3}>
            <Typography color="text.secondary" sx={{ maxWidth: 820 }}>
              Copies Seizu records into the graph as searchable{' '}
              <Box component="span" sx={{ fontFamily: fontFamilyMono }}>
                Seizu*
              </Box>{' '}
              nodes. Anything a dataset syncs can be read by every role with
              graph access ({readers.join(', ') || 'none'}), whatever that
              role&apos;s permissions on the record itself. Each dataset is
              fully checked against the store every{' '}
              {formatInterval(status.reconcile_interval_seconds)}.
            </Typography>
            {status.pending_events > 0 ? (
              <Typography variant="body2" color="text.secondary">
                {status.pending_events} change
                {status.pending_events === 1 ? '' : 's'} waiting to sync.
              </Typography>
            ) : null}
            {notice ? (
              <Alert severity="info" onClose={() => setNotice(null)}>
                {notice}
              </Alert>
            ) : null}
            {status.datasets.map((dataset) => (
              <DatasetCard
                key={dataset.dataset}
                dataset={dataset}
                canWrite={canWrite}
                busy={busyDataset === dataset.dataset}
                onEnable={() => openChange(dataset, true)}
                onDisable={() => openChange(dataset, false)}
                onReconcile={() => void reconcile(dataset)}
              />
            ))}
          </Stack>
        ) : null}
      </ListViewState>

      <Dialog
        open={pending !== null}
        onClose={() => {
          if (!saving) setPending(null);
        }}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>
          {pending?.enable ? 'Enable' : 'Disable'} {pending?.dataset.title}?
        </DialogTitle>
        <DialogContent>
          {saveError ? (
            <Alert severity="error" sx={{ mb: 2 }}>
              {saveError}
            </Alert>
          ) : null}
          {pending?.enable ? (
            <Stack spacing={2}>
              <Typography>
                The graph has no per-record access control. Once synced, this
                data can be read by these roles through Cypher queries, report
                panels, tools and workflows:
              </Typography>
              <Box component="ul" sx={{ m: 0, pl: 2.5 }}>
                {readers.map((reader) => (
                  <Typography component="li" key={reader}>
                    {reader}
                  </Typography>
                ))}
              </Box>
              <FieldList
                title="What is synced"
                items={pending.dataset.synced}
              />
              <FormControlLabel
                control={
                  <Checkbox
                    checked={acknowledged}
                    onChange={(event) => setAcknowledged(event.target.checked)}
                  />
                }
                label="I confirm every role listed above may read this data."
              />
            </Stack>
          ) : (
            <Typography>
              Every node this dataset wrote is removed from the graph by the
              next sync pass. Until then the dataset shows as purge pending and
              its nodes are still readable in the graph.
            </Typography>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPending(null)} disabled={saving}>
            Cancel
          </Button>
          <Button
            variant="contained"
            color={pending?.enable ? 'primary' : 'warning'}
            onClick={() => void confirmChange()}
            disabled={saving || (pending?.enable === true && !acknowledged)}
          >
            {saving ? (
              <CircularProgress size={20} />
            ) : pending?.enable ? (
              'Enable'
            ) : (
              'Disable'
            )}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
