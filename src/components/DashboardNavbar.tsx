import { FormEvent, useContext, useState } from 'react';
import {
  AppBar,
  AppBarProps,
  Box,
  IconButton,
  InputBase,
  ListItemIcon,
  ListItemText,
  Menu,
  MenuItem,
  Toolbar,
  Tooltip,
  Typography,
} from '@mui/material';
import LogoutIcon from '@mui/icons-material/Logout';
import MenuIcon from '@mui/icons-material/Menu';
import MenuOpenIcon from '@mui/icons-material/MenuOpen';
import SearchIcon from '@mui/icons-material/Search';
import { alpha } from '@mui/material/styles';

import { logout } from 'src/api/authClient';
import { AuthConfigContext } from 'src/authConfig.context';
import { useCurrentUser } from 'src/hooks/useCurrentUser';
import {
  DASHBOARD_NAVBAR_HEIGHT,
  DASHBOARD_SIDEBAR_WIDTH_VAR,
} from 'src/components/dashboardLayoutConstants';
import { getUserAvatarSeed, getUserDisplayName } from 'src/utils/userDisplay';
import { Link as RouterLink, useNavigate } from 'react-router-dom';
import { SEARCH_QUERY_MAX_CHARS } from 'src/hooks/useReportSearch';
import Hidden from './Hidden';
import Logo from './Logo';
import UserAvatar from './UserAvatar';

/** Opens the search page; below sm it is an icon that goes straight there. */
function NavbarSearch() {
  const navigate = useNavigate();
  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const value = new FormData(form).get('q');
    const query = typeof value === 'string' ? value.trim() : '';
    navigate(
      query ? `/app/search?q=${encodeURIComponent(query)}` : '/app/search',
    );
    form.reset();
  };
  return (
    <>
      <Box
        component="form"
        role="search"
        onSubmit={handleSubmit}
        sx={(theme) => ({
          display: { xs: 'none', sm: 'flex' },
          alignItems: 'center',
          gap: 1,
          ml: 2,
          px: 1.5,
          width: { sm: 220, md: 320 },
          borderRadius: 1,
          bgcolor: alpha(theme.palette.common.white, 0.08),
          '&:focus-within': {
            bgcolor: alpha(theme.palette.common.white, 0.14),
          },
        })}
      >
        <SearchIcon fontSize="small" />
        <InputBase
          name="q"
          placeholder="Search reports"
          sx={{ color: 'inherit', flex: 1 }}
          inputProps={{
            'aria-label': 'Search reports',
            maxLength: SEARCH_QUERY_MAX_CHARS,
          }}
        />
      </Box>
      <Box sx={{ display: { xs: 'flex', sm: 'none' } }}>
        <Tooltip title="Search reports">
          <IconButton
            aria-label="Search reports"
            color="inherit"
            component={RouterLink}
            to="/app/search"
          >
            <SearchIcon />
          </IconButton>
        </Tooltip>
      </Box>
    </>
  );
}

interface DashboardNavbarProps extends Omit<AppBarProps, 'children'> {
  onMobileNavOpen: () => void;
  onSidebarToggle?: () => void;
  sidebarCollapsed?: boolean;
}

function DashboardNavbar({
  onMobileNavOpen,
  onSidebarToggle,
  sidebarCollapsed = false,
  sx,
  ...rest
}: DashboardNavbarProps) {
  const currentUser = useCurrentUser();
  const { auth_required } = useContext(AuthConfigContext);
  const [userMenuAnchor, setUserMenuAnchor] = useState<null | HTMLElement>(
    null,
  );

  const handleLogout = async () => {
    setUserMenuAnchor(null);
    // Swallow logout errors — the backend clears the cookie on its side
    // regardless, so the user always ends up effectively logged out after
    // the page navigation below. Surfacing an error here would be more
    // confusing than helpful.
    let postLogoutUrl: string | null = null;
    try {
      postLogoutUrl = (await logout()).post_logout_url;
    } catch {
      /* noop */
    }
    window.location.assign(postLogoutUrl ?? '/logged-out');
  };

  // Read off the user already loaded here rather than a second hook: search
  // needs reports:read, and the box is useless without it.
  const canSearch = !!currentUser?.permissions?.includes('reports:read');
  const userName = getUserDisplayName(currentUser);
  const userAvatarSeed = getUserAvatarSeed(currentUser);

  const retVal = (
    <AppBar
      sx={[
        (theme) => ({
          transition: theme.transitions.create(['left', 'width'], {
            duration: theme.transitions.duration.shorter,
          }),
          [theme.breakpoints.up('lg')]: {
            left: `var(${DASHBOARD_SIDEBAR_WIDTH_VAR})`,
            width: `calc(100% - var(${DASHBOARD_SIDEBAR_WIDTH_VAR}))`,
          },
        }),
        ...(Array.isArray(sx) ? sx : [sx]),
      ]}
      {...rest}
    >
      {/* The page reserves DASHBOARD_NAVBAR_HEIGHT at every width; MUI's
          toolbar is shorter on phones, which left a strip of canvas under it. */}
      <Toolbar sx={{ minHeight: { xs: DASHBOARD_NAVBAR_HEIGHT } }}>
        {/* Below lg the sidebar is a drawer, so the bar carries the way to
            open it and the wordmark, at the start where both are expected. */}
        <Hidden lgUp>
          <IconButton
            aria-label="Open navigation"
            color="inherit"
            edge="start"
            onClick={onMobileNavOpen}
          >
            <MenuIcon />
          </IconButton>
          <Box
            component={RouterLink}
            to="/app/dashboard"
            sx={{ display: 'flex', ml: 1 }}
          >
            <Logo height={28} />
          </Box>
        </Hidden>
        {onSidebarToggle && (
          <Hidden>
            <Tooltip
              title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            >
              <IconButton
                aria-label={
                  sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'
                }
                color="inherit"
                size="small"
                onClick={onSidebarToggle}
              >
                {sidebarCollapsed ? <MenuIcon /> : <MenuOpenIcon />}
              </IconButton>
            </Tooltip>
          </Hidden>
        )}
        {canSearch && <NavbarSearch />}
        <Box sx={{ flexGrow: 1 }} />
        {currentUser && (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, ml: 1 }}>
            <Typography
              variant="body2"
              color="inherit"
              sx={{ display: { xs: 'none', sm: 'block' } }}
            >
              {userName}
            </Typography>
            <Tooltip title="User menu">
              <IconButton
                aria-label="User menu"
                color="inherit"
                size="small"
                onClick={(event) => setUserMenuAnchor(event.currentTarget)}
              >
                <UserAvatar name={userAvatarSeed} />
              </IconButton>
            </Tooltip>
            <Menu
              anchorEl={userMenuAnchor}
              open={!!userMenuAnchor}
              onClose={() => setUserMenuAnchor(null)}
              anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
              transformOrigin={{ vertical: 'top', horizontal: 'right' }}
              slotProps={{ paper: { sx: { minWidth: 220 } } }}
            >
              <Box sx={{ px: 2, py: 1 }}>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>
                  {userName}
                </Typography>
              </Box>
              {auth_required && (
                <MenuItem onClick={handleLogout}>
                  <ListItemIcon>
                    <LogoutIcon fontSize="small" />
                  </ListItemIcon>
                  <ListItemText>Log out</ListItemText>
                </MenuItem>
              )}
            </Menu>
          </Box>
        )}
      </Toolbar>
    </AppBar>
  );
  return retVal;
}

export default DashboardNavbar;
