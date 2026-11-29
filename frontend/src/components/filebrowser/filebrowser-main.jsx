/**
 * @license
 * Copyright (c) 2025 Efstratios Goudelis
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program. If not, see <https://www.gnu.org/licenses/>.
 *
 */

import React, { useCallback, useEffect, useState, useMemo, useRef } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import {Box,CircularProgress,Alert,Grid,Card,CardMedia,CardContent,CardActions,Typography,Chip,IconButton,Tooltip,FormControl,FormControlLabel,InputLabel,Select,MenuItem,Menu,Dialog,DialogTitle,DialogContent,DialogActions,ListItemText,ListItemIcon,Pagination,LinearProgress,TextField,Stack,Switch,ToggleButton,ToggleButtonGroup,useMediaQuery,} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import DeleteIcon from '@mui/icons-material/Delete';
import DownloadIcon from '@mui/icons-material/Download';
import RefreshIcon from '@mui/icons-material/Refresh';
import InfoIcon from '@mui/icons-material/Info';
import SortIcon from '@mui/icons-material/Sort';
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward';
import ArrowDownwardIcon from '@mui/icons-material/ArrowDownward';
import FiberManualRecordIcon from '@mui/icons-material/FiberManualRecord';
import CameraAltIcon from '@mui/icons-material/CameraAlt';
import RadioIcon from '@mui/icons-material/Radio';
import StorageIcon from '@mui/icons-material/Storage';
import SatelliteAltIcon from '@mui/icons-material/SatelliteAlt';
import CellTowerIcon from '@mui/icons-material/CellTower';
import CheckBoxOutlineBlankIcon from '@mui/icons-material/CheckBoxOutlineBlank';
import CheckBoxIcon from '@mui/icons-material/CheckBox';
import SelectAllIcon from '@mui/icons-material/SelectAll';
import DeselectIcon from '@mui/icons-material/Deselect';
import InsertDriveFileIcon from '@mui/icons-material/InsertDriveFile';
import AudiotrackIcon from '@mui/icons-material/Audiotrack';
import SubjectIcon from '@mui/icons-material/Subject';
import ImageIcon from '@mui/icons-material/Image';
import ViewModuleIcon from '@mui/icons-material/ViewModule';
import ViewListIcon from '@mui/icons-material/ViewList';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import BuildIcon from '@mui/icons-material/Build';
import CleaningServicesIcon from '@mui/icons-material/CleaningServices';
import { useSocket } from '../common/socket.jsx';
import {
    fetchFiles,
    fetchFileDetails,
    deleteLibraryItems,
    startBackgroundTask,
    setSortBy,
    toggleSortOrder,
    toggleFilter,
    setAllFilters,
    setSearch,
    setPage,
    setPageSize,
    toggleItemSelection,
    selectAllItems,
    clearSelection,
    toggleSelectionMode,
    markFileBrowserVisited,
    setFileBrowserVisible,
    setViewMode,
    setTableColumnVisibility,
} from './filebrowser-slice.jsx';
import { toast } from 'react-toastify';
import { useTranslation } from 'react-i18next';
import CapsButton from '../common/capsbutton.jsx';
import RecordingDialog from './recording-dialog.jsx';
import {useDialogNavigation} from '../common/dialog-navigation.jsx';
import DialogLoadState from '../common/dialog-load-state.jsx';
import TelemetryViewerDialog from './telemetry-viewer-dialog.jsx';
import AudioDialog from './audio-dialog.jsx';
import TranscriptionDialog from './transcription-dialog.jsx';
import FileTableView from './file-table-view.jsx';
import FileColumnSelector from './file-column-selector.jsx';
import MeteorM2xLrptFolderDialog from './meteor-m2x-lrpt-folder-dialog.jsx';
import MeteorHrptFolderDialog from './meteor-hrpt-folder-dialog.jsx';
import ObservationFolderDialog from './observation-folder-dialog.jsx';
import RadiosondeFolderDialog from './radiosonde-folder-dialog.jsx';
import AircraftFolderDialog from './aircraft-folder-dialog.jsx';
import MeshtasticFolderDialog from './meshtastic-folder-dialog.jsx';
import AprsFolderDialog from './aprs-folder-dialog.jsx';
import ProcessingDialog from './processing-dialog.jsx';
import PurgeDialog from './purge-dialog.jsx';
import ImageViewerDialog from '../common/image-viewer-dialog.jsx';
import ResponsiveActionButton from '../common/responsive-action-button.jsx';
import DecodedFolderThumbnail from './decoded-folder-thumbnail.jsx';
import { CaptureBundleBadge, CaptureBundleIcon } from './capture-bundle-type.jsx';
import { buildFileBrowserDisplayItem, getDecodedFolderDescription, getFileBrowserDate, isFileBrowserDateApproximate } from './filebrowser-display-item.js';
import FileTypeFilter from './file-type-filter.jsx';
import FileSearchInput from './file-search-input.jsx';
import FileSearchMatch from './file-search-match.jsx';
import { getWaterfallRecordingPath } from './waterfall-recording-path.js';
import { getRunningWaterfallPaths, isWaterfallRunningForItem } from './waterfall-task-status.js';
import WaterfallGenerationOverlay from './waterfall-generation-overlay.jsx';
import { getAvailableColorMaps } from '../waterfall/worker-modules/color-maps.js';

function formatBytes(bytes) {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB', 'PB'];
    const i = Math.min(Math.floor(Math.log(bytes) / Math.log(k)), sizes.length - 1);
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
}

function formatDuration(startTime, endTime) {
    if (!startTime) return null;

    // Clean up timestamps that may have both +00:00 and Z (invalid format)
    const cleanStart = typeof startTime === 'string' ? startTime.replace(/\+00:00Z$/, 'Z') : startTime;
    const cleanEnd = typeof endTime === 'string' ? endTime.replace(/\+00:00Z$/, 'Z') : endTime;

    const start = new Date(cleanStart);
    const end = cleanEnd ? new Date(cleanEnd) : new Date();

    // Check if dates are valid
    if (isNaN(start.getTime()) || isNaN(end.getTime())) {
        console.error('Invalid date in formatDuration:', { startTime, endTime });
        return null;
    }

    const diffMs = end - start;

    if (diffMs < 0) return null;

    const totalSeconds = Math.floor(diffMs / 1000);
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;

    return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

function getLanguageFlag(langCode) {
    // Map language codes to country flag emojis
    const flagMap = {
        'en': '🇬🇧', 'en-US': '🇺🇸', 'en-GB': '🇬🇧',
        'es': '🇪🇸', 'fr': '🇫🇷', 'de': '🇩🇪', 'it': '🇮🇹',
        'pt': '🇵🇹', 'pt-BR': '🇧🇷', 'pt-PT': '🇵🇹',
        'ru': '🇷🇺', 'zh': '🇨🇳', 'ja': '🇯🇵', 'ko': '🇰🇷',
        'ar': '🇸🇦', 'hi': '🇮🇳', 'nl': '🇳🇱', 'pl': '🇵🇱',
        'sv': '🇸🇪', 'no': '🇳🇴', 'da': '🇩🇰', 'fi': '🇫🇮',
        'tr': '🇹🇷', 'el': '🇬🇷', 'he': '🇮🇱', 'th': '🇹🇭',
        'vi': '🇻🇳', 'id': '🇮🇩', 'ms': '🇲🇾', 'uk': '🇺🇦',
        'cs': '🇨🇿', 'sk': '🇸🇰', 'ro': '🇷🇴', 'hu': '🇭🇺',
        'bg': '🇧🇬', 'hr': '🇭🇷', 'sr': '🇷🇸', 'sl': '🇸🇮',
    };
    return flagMap[langCode] || '🌐';
}

const WATERFALL_FFT_OPTIONS = [512, 1024, 2048, 4096, 8192, 16384, 32768, 65536];
const WATERFALL_WINDOW_OPTIONS = ['hann', 'hamming', 'blackman'];
const WATERFALL_COLOR_MAP_OPTIONS = getAvailableColorMaps();
const WATERFALL_OVERLAP_OPTIONS = [
    { value: 0, label: '0%' },
    { value: 0.1, label: '10%' },
    { value: 0.2, label: '20%' },
    { value: 0.25, label: '25%' },
    { value: 0.4, label: '40%' },
    { value: 0.5, label: '50%' },
    { value: 0.6, label: '60%' },
    { value: 0.75, label: '75%' },
];
const DEFAULT_WATERFALL_TASK_OPTIONS = Object.freeze({
    fft_size: 16384,
    max_height: 6000,
    window: 'hann',
    color_map: 'cosmic',
    overlap: 0.5,
    auto_scale_db_range: true,
    db_min: -80,
    db_max: 0,
});

const buildWaterfallDialogDefaults = () => ({ ...DEFAULT_WATERFALL_TASK_OPTIONS });

const TOOLBAR_COMPACT_QUERY = '@container file-browser (max-width: 1000px)';

const clampNumber = (value, min, max, fallback) => {
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) {
        return fallback;
    }
    return Math.min(Math.max(numeric, min), max);
};

const buildWaterfallTaskOptionsPayload = (options) => {
    const fftSize = Number(options.fft_size);
    const overlap = clampNumber(options.overlap, 0, 0.75, 0.5);
    const maxHeight = Math.round(clampNumber(options.max_height, 64, 12000, 6000));
    const dbMin = clampNumber(options.db_min, -220, 80, -80);
    const dbMax = clampNumber(options.db_max, -220, 80, 0);
    const colorMap = WATERFALL_COLOR_MAP_OPTIONS.some((map) => map.id === options.color_map)
        ? options.color_map
        : 'cosmic';

    const payload = {
        fft_size: WATERFALL_FFT_OPTIONS.includes(fftSize) ? fftSize : 16384,
        max_height: maxHeight,
        window: WATERFALL_WINDOW_OPTIONS.includes(options.window) ? options.window : 'hann',
        color_map: colorMap,
        overlap,
        auto_scale_db_range: Boolean(options.auto_scale_db_range),
    };

    if (!payload.auto_scale_db_range) {
        payload.db_range = dbMin < dbMax ? [dbMin, dbMax] : [-80, 0];
    }

    return payload;
};

export default function FileBrowserMain() {
    const navigation = useDialogNavigation();
    const routeRequest = useRef(0);
    const fileDialogs = navigation?.dialogs?.filter(dialog => ['items', 'artifacts'].includes(dialog.type)) || [];
    const fileRouteKey = JSON.stringify(fileDialogs);
    const fileRouteActive = ['items', 'artifacts'].includes(navigation?.dialogs?.at(-1)?.type);
    const [routeLoad, setRouteLoad] = useState(null);
    const closeViewer = fallback => navigation && fileDialogs.length ? navigation.close() : fallback();
    const dispatch = useDispatch();
    const { socket } = useSocket();
    const { t } = useTranslation('filebrowser');
    const theme = useTheme();
    const isSmallScreen = useMediaQuery(theme.breakpoints.down('sm'));
    const isMediumScreen = useMediaQuery(theme.breakpoints.down('md'));

    // Get timezone preference
    const timezone = useSelector((state) => {
        const tzPref = state.preferences?.preferences?.find(p => p.name === 'timezone');
        return tzPref?.value || 'UTC';
    });

    const locale = useSelector((state) => {
        const localePref = state.preferences?.preferences?.find(p => p.name === 'locale');
        const value = localePref?.value;
        // Return undefined for 'browser' to use browser default, otherwise return the specific locale
        return (value === 'browser' || !value) ? undefined : value;
    });

    // Timezone and locale-aware date formatting functions
    const formatDate = (isoDate) => {
        const date = new Date(isoDate);
        return date.toLocaleString(locale, { timeZone: timezone });
    };

    const formatRelativeTime = (isoDate) => {
        if (!isoDate) return '—';
        const date = new Date(isoDate);
        const now = new Date();
        const diffMs = now - date;
        const diffSecs = Math.floor(diffMs / 1000);
        const diffMins = Math.floor(diffSecs / 60);
        const diffHours = Math.floor(diffMins / 60);
        const diffDays = Math.floor(diffHours / 24);

        if (diffSecs < 60) return t('humanize.date.just_now', { ns: 'common', defaultValue: 'just now' });
        if (diffMins === 1) return t('humanize.date.minute_ago', { ns: 'common', count: diffMins, defaultValue: '1 minute ago' });
        if (diffMins < 60) return t('humanize.date.minutes_ago', { ns: 'common', count: diffMins, defaultValue: `${diffMins} minutes ago` });
        if (diffHours === 1) return t('humanize.date.hour_ago', { ns: 'common', count: diffHours, defaultValue: '1 hour ago' });
        if (diffHours < 24) return t('humanize.date.hours_ago', { ns: 'common', count: diffHours, defaultValue: `${diffHours} hours ago` });
        if (diffDays === 1) return t('humanize.date.day_ago', { ns: 'common', count: diffDays, defaultValue: '1 day ago' });
        if (diffDays < 7) return t('humanize.date.days_ago', { ns: 'common', count: diffDays, defaultValue: `${diffDays} days ago` });

        const weeks = Math.floor(diffDays / 7);
        if (diffDays < 30) {
            if (weeks === 1) return t('humanize.date.week_ago', { ns: 'common', count: weeks, defaultValue: '1 week ago' });
            return t('humanize.date.weeks_ago', { ns: 'common', count: weeks, defaultValue: `${weeks} weeks ago` });
        }

        const months = Math.floor(diffDays / 30);
        if (diffDays < 365) {
            if (months === 1) return t('humanize.date.month_ago', { ns: 'common', count: months, defaultValue: '1 month ago' });
            return t('humanize.date.months_ago', { ns: 'common', count: months, defaultValue: `${months} months ago` });
        }

        const years = Math.floor(diffDays / 365);
        if (years === 1) return t('humanize.date.year_ago', { ns: 'common', count: years, defaultValue: '1 year ago' });
        return t('humanize.date.years_ago', { ns: 'common', count: years, defaultValue: `${years} years ago` });
    };

    const {
        files,
        filesLoading,
        filesError,
        page,
        total,
        search,
        sortBy,
        sortOrder,
        filters,
        diskUsage,
        selectedItems,
        selectionMode,
        viewMode,
        tableColumnVisibility,
    } = useSelector((state) => state.filebrowser);
    const backgroundTasks = useSelector((state) => state.backgroundTasks);
    const runningWaterfallPaths = useMemo(
        () => getRunningWaterfallPaths(backgroundTasks),
        [backgroundTasks]
    );

    const pageSize = useMemo(() => {
        if (viewMode !== 'card') return 12;
        if (isSmallScreen) return 6;
        if (isMediumScreen) return 10;
        return 10;
    }, [viewMode, isSmallScreen, isMediumScreen]);

    // Keep the persisted query state in sync with responsive presentation so
    // socket-driven page refreshes request the same page size as this view.
    useEffect(() => {
        dispatch(setPageSize(pageSize));
    }, [dispatch, pageSize]);

    const [selectedItem, setSelectedItem] = useState(null);
    const [detailsOpen, setDetailsOpen] = useState(false);
    const [timeTick, setTimeTick] = useState(0);
    const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
    const [itemToDelete, setItemToDelete] = useState(null);
    const [batchDeleteDialogOpen, setBatchDeleteDialogOpen] = useState(false);
    const [isDeleting, setIsDeleting] = useState(false);
    const [itemToDownload, setItemToDownload] = useState(null);
    const downloadSize = itemToDownload?.data_size ?? itemToDownload?.size;
    const [telemetryViewerOpen, setTelemetryViewerOpen] = useState(false);
    const [telemetryFile, setTelemetryFile] = useState(null);
    const [telemetryMetadata, setTelemetryMetadata] = useState(null);
    const [telemetryRevision, setTelemetryRevision] = useState(0);
    const [audioDialogOpen, setAudioDialogOpen] = useState(false);
    const [audioFile, setAudioFile] = useState(null);
    const [audioMetadata, setAudioMetadata] = useState(null);
    const [transcriptionDialogOpen, setTranscriptionDialogOpen] = useState(false);
    const [transcriptionFile, setTranscriptionFile] = useState(null);
    const [meteorM2xLrptFolderDialogOpen, setMeteorM2xLrptFolderDialogOpen] = useState(false);
    const [meteorM2xLrptFolder, setMeteorM2xLrptFolder] = useState(null);
    const [meteorHrptFolderDialogOpen, setMeteorHrptFolderDialogOpen] = useState(false);
    const [meteorHrptFolder, setMeteorHrptFolder] = useState(null);
    const [observationFolderDialogOpen, setObservationFolderDialogOpen] = useState(false);
    const [observationFolder, setObservationFolder] = useState(null);
    const [radiosondeFolder, setRadiosondeFolder] = useState(null);
    const [aircraftFolder, setAircraftFolder] = useState(null);
    const [meshtasticFolder, setMeshtasticFolder] = useState(null);
    const [aprsFolder, setAprsFolder] = useState(null);
    const [returnToObservationFolder, setReturnToObservationFolder] = useState(false);
    const [processingDialogOpen, setProcessingDialogOpen] = useState(false);
    const [processingRecording, setProcessingRecording] = useState(null);
    const [processingMenuAnchorEl, setProcessingMenuAnchorEl] = useState(null);
    const [processingMenuRecording, setProcessingMenuRecording] = useState(null);
    const [waterfallDialogOpen, setWaterfallDialogOpen] = useState(false);
    const [waterfallDialogRecording, setWaterfallDialogRecording] = useState(null);
    const [returnToObservationAfterWaterfall, setReturnToObservationAfterWaterfall] = useState(false);
    const [waterfallTaskOptions, setWaterfallTaskOptions] = useState(() =>
        buildWaterfallDialogDefaults()
    );
    const [purgeDialogOpen, setPurgeDialogOpen] = useState(false);
    const handleSearchChange = useCallback((value) => dispatch(setSearch(value)), [dispatch]);

    // Opening the page acknowledges earlier files. Leaving acknowledges any
    // additions received while the user was viewing the live library.
    useEffect(() => {
        dispatch(setFileBrowserVisible(true));
        dispatch(markFileBrowserVisited());
        return () => {
            dispatch(setFileBrowserVisible(false));
            dispatch(markFileBrowserVisited());
        };
    }, [dispatch]);

    // Relative card labels and active recording durations depend on the clock,
    // not on a new inventory response. Tick at each minute boundary so an open
    // File Browser stays current without repeatedly querying the backend.
    useEffect(() => {
        let intervalId;
        const refreshTimeLabels = () => setTimeTick((previous) => previous + 1);
        const millisecondsToNextMinute = 60_000 - (Date.now() % 60_000);
        const timeoutId = window.setTimeout(() => {
            refreshTimeLabels();
            intervalId = window.setInterval(refreshTimeLabels, 60_000);
        }, millisecondsToNextMinute);

        return () => {
            window.clearTimeout(timeoutId);
            if (intervalId) window.clearInterval(intervalId);
        };
    }, []);

    // Query one server-side page whenever its query parameters change.
    useEffect(() => {
        if (socket) {
            dispatch(fetchFiles({
                socket,
                filters,
                search,
                sortBy,
                sortOrder,
                page,
                pageSize,
            }));
        }
    }, [socket, dispatch, filters, search, sortBy, sortOrder, page, pageSize]);

    // The global listener refreshes the library page, while an open dialog
    // needs its own fresh detail payload after a waterfall is replaced.
    useEffect(() => {
        if (!socket) return;

        let active = true;
        let refreshSequence = 0;
        const handleFileBrowserState = (state) => {
            switch (state.action) {
                case 'delete-batch':
                    // Show toast for batch delete
                    if (state.success_count > 0) {
                        toast.success(state.message);
                    }
                    if (state.failed_count > 0) {
                        toast.warning(t('toast.batch_delete_partial', 'Some items could not be deleted'));
                    }
                    break;
                case 'waterfall-generated': {
                    const sequence = ++refreshSequence;
                    const refreshOpenDetails = async () => {
                        const observationId = observationFolder?.id;
                        const observationVisible = observationFolderDialogOpen || returnToObservationFolder || returnToObservationAfterWaterfall;
                        if (observationId && observationVisible) {
                            const folder = await dispatch(fetchFileDetails({ socket, id: observationId })).unwrap();
                            if (!active || sequence !== refreshSequence) return;
                            setObservationFolder((current) => current?.id === folder.id ? folder : current);
                            // A recording viewer opened from this bundle can be
                            // on top of the folder dialog when generation ends.
                            setSelectedItem((current) => {
                                if (current?.type === 'recording' && current.observation_bundle === folder.foldername) {
                                    const updated = folder.recordings?.find((recording) => recording.name === current.name);
                                    return updated ? { ...current, ...updated } : current;
                                }
                                if (current?.type === 'snapshot' && current.url?.startsWith(`${folder.url}/`)) {
                                    const updated = folder.images?.find((image) => image.path === current.path);
                                    return updated ? { ...current, ...updated } : current;
                                }
                                return current;
                            });
                        }
                        if (detailsOpen && selectedItem?.type === 'recording' && selectedItem.id) {
                            const recording = await dispatch(fetchFileDetails({ socket, id: selectedItem.id })).unwrap();
                            if (!active || sequence !== refreshSequence) return;
                            setSelectedItem((current) => current?.id === recording.id ? recording : current);
                        }
                    };
                    // A background refresh should not interrupt the viewer if
                    // the item was deleted or became unavailable meanwhile.
                    refreshOpenDetails().catch(() => {});
                    break;
                }
            }
        };

        socket.on('file_browser_state', handleFileBrowserState);

        return () => {
            active = false;
            socket.off('file_browser_state', handleFileBrowserState);
        };
    }, [socket, t, dispatch, observationFolder?.id, observationFolderDialogOpen,
        returnToObservationFolder, returnToObservationAfterWaterfall,
        detailsOpen, selectedItem?.id, selectedItem?.type]);

    // The inventory already sorted and paged this response.  Formatting stays
    // local because it is purely presentational.
    const displayItems = useMemo(() => {
        return files.map(item => buildFileBrowserDisplayItem(item, formatDuration));
    }, [files, timeTick]);

    // Group files by day for table view
    const filesByDay = useMemo(() => {
        if (viewMode !== 'table') return [];

        const grouped = {};
        displayItems.forEach(item => {
            const timestamp = getFileBrowserDate(item, sortBy);
            const date = timestamp ? new Date(timestamp) : null;
            const dayKey = date ? date.toLocaleDateString('en-US', {
                timeZone: timezone,
                year: 'numeric',
                month: 'long',
                day: 'numeric'
            }) : t('dates.unavailable', 'Date unavailable');

            if (!grouped[dayKey]) {
                grouped[dayKey] = {
                    date: date,
                    dateKey: dayKey,
                    files: []
                };
            }
            grouped[dayKey].files.push(item);
        });

        // Sort day groups by date
        const sortedDays = Object.values(grouped).sort((a, b) => {
            if (!a.date) return b.date ? 1 : 0;
            if (!b.date) return -1;
            return sortOrder === 'desc' ? b.date - a.date : a.date - b.date;
        });

        return sortedDays;
    }, [displayItems, viewMode, sortBy, sortOrder, timezone, t]);

    const handleSortChange = (event) => {
        dispatch(setSortBy(event.target.value));
    };

    const handleRefresh = () => {
        if (socket) {
            dispatch(fetchFiles({
                socket,
                reconcile: true,
                filters,
                search,
                sortBy,
                sortOrder,
                page,
                pageSize,
            }));
        }
    };

    const handlePageChange = (event, value) => {
        dispatch(setPage(value));
    };

    const handleShowDetails = async (item, fromRoute = false, request = null) => {
        if (navigation && !fromRoute && item.id) {
            navigation.open('items', item.id, {item});
            return;
        }
        if (item.folder_kind === 'aprs') {
            setAprsFolder(item);
            return;
        }
        if (item.folder_kind === 'meshtastic') {
            setMeshtasticFolder(item);
            return;
        }
        if (item.folder_kind === 'adsb') {
            setAircraftFolder(item);
            return;
        }
        if (item.folder_kind === 'radiosonde') {
            setRadiosondeFolder(item);
            return;
        }
        let detail = item;
        if (socket && item.id && !fromRoute) {
            try {
                detail = await dispatch(fetchFileDetails({ socket, id: item.id })).unwrap();
            } catch (error) {
                toast.error(t('toast.details_failed', 'Failed to load file details: {{error}}', { error }));
                return;
            }
        }
        if (request != null && request !== routeRequest.current) return;
        // Route to appropriate dialog based on item type
        if (detail.type === 'decoded_folder') {
            if (detail.folder_kind === 'observation') {
                setObservationFolder(detail);
                setObservationFolderDialogOpen(true);
            } else if (detail.pipeline === 'meteor_hrpt') {
                handleViewMeteorHrptFolder(detail);
            } else {
                handleViewMeteorM2xLrptFolder(detail);
            }
        } else if (detail.type === 'decoded') {
            await handleViewTelemetry(detail, true, request);
        } else if (detail.type === 'audio') {
            await handleViewAudio(detail);
        } else if (detail.type === 'transcription') {
            await handleViewTranscription(detail);
        } else {
            setSelectedItem(detail);
            setDetailsOpen(true);
        }
    };

    const handleDelete = (item) => {
        setItemToDelete(item);
        setDeleteDialogOpen(true);
    };

    const handleDeleteObservation = () => {
        if (!observationFolder?.id) return;
        handleDelete(observationFolder);
    };

    const handleCloseDeleteDialog = () => {
        // Keep feedback visible until the server acknowledges the deletion.
        if (isDeleting) return;
        setDeleteDialogOpen(false);
        setItemToDelete(null);
    };

    const confirmDelete = async () => {
        if (itemToDelete && socket && !isDeleting) {
            const request = routeRequest.current;
            setIsDeleting(true);
            try {
                await dispatch(deleteLibraryItems({ socket, ids: [itemToDelete.id] })).unwrap();

                setDeleteDialogOpen(false);
                setItemToDelete(null);
                if (navigation && fileDialogs.length && request === routeRequest.current) navigation.close();
                if (itemToDelete.folder_kind === 'observation') {
                    setObservationFolderDialogOpen(false);
                    setObservationFolder(null);
                }
                if (itemToDelete.folder_kind === 'radiosonde') setRadiosondeFolder(null);
                if (itemToDelete.folder_kind === 'adsb') setAircraftFolder(null);
                if (itemToDelete.folder_kind === 'meshtastic') setMeshtasticFolder(null);
                if (itemToDelete.folder_kind === 'aprs') setAprsFolder(null);
            } catch (error) {
                // Error will be shown by socket error event listener, but show local toast too
                toast.error(t('toast.delete_failed', 'Failed to delete: {{error}}', { error }));
            } finally {
                setIsDeleting(false);
            }
        }
    };

    const handleDownload = (item) => {
        if (item.type === 'recording') {
            window.open(item.download_urls.data, '_blank');
            setTimeout(() => {
                window.open(item.download_urls.meta, '_blank');
            }, 100);
        } else if (item.download_url) {
            window.open(item.download_url, '_blank');
        } else {
            window.open(item.url, '_blank');
        }
    };

    const confirmDownload = () => {
        if (!itemToDownload) return;
        // Start transfers only after confirmation, directly from the user's click.
        handleDownload(itemToDownload);
        setItemToDownload(null);
    };

    const handleViewTelemetry = async (item, fromRoute = false, request = null) => {
        if (navigation && !fromRoute && item.id) {
            navigation.open('items', item.id, {item});
            return;
        }
        if (item.type !== 'decoded') return;

        try {
            // Fetch metadata JSON file - handle both .bin and .png extensions
            let metadataUrl;
            if (item.url.endsWith('.png')) {
                metadataUrl = item.url.replace('.png', '.json');
            } else if (item.url.endsWith('.bin')) {
                metadataUrl = item.url.replace('.bin', '.json');
            } else {
                // Fallback: append .json
                metadataUrl = item.url + '.json';
            }

            const response = await fetch(metadataUrl);
            const metadata = await response.json();

            if (request != null && request !== routeRequest.current) return;
            // For SSTV images (.png), show simple preview with metadata
            if (item.url.endsWith('.png')) {
                setSelectedItem({ ...item, metadata });
                setDetailsOpen(true);
            } else {
                // For other decoded files, use telemetry viewer
                setTelemetryFile(item);
                setTelemetryMetadata(metadata);
                setTelemetryViewerOpen(true);
            }
        } catch (error) {
            if (request != null && request !== routeRequest.current) return;
            if (fromRoute) throw error;
            toast.error(`Failed to load telemetry metadata: ${error.message}`);
        }
    };

    const handleViewAudio = async (item) => {
        if (item.type !== 'audio') return;

        // Metadata is already included in the item from the backend
        setAudioFile(item);
        setAudioMetadata(item.metadata);
        setAudioDialogOpen(true);
    };

    const handleViewTranscription = async (item) => {
        if (item.type !== 'transcription') return;

        // Open the transcription dialog with the item data
        setTranscriptionFile(item);
        setTranscriptionDialogOpen(true);
    };

    const handleViewMeteorM2xLrptFolder = (item) => {
        if (item.type !== 'decoded_folder') return;

        // Open the METEOR M2-X LRPT folder dialog with the item data
        setMeteorM2xLrptFolder(item);
        setMeteorM2xLrptFolderDialogOpen(true);
    };

    const handleViewMeteorHrptFolder = (item) => {
        if (item.type !== 'decoded_folder') return;

        // Open the METEOR HRPT folder dialog with the item data
        setMeteorHrptFolder(item);
        setMeteorHrptFolderDialogOpen(true);
    };

    const handleObservationArtifact = async (artifact, fromRoute = false, request = null, parentFolder = observationFolder) => {
        const viewable = ['decoded_folder', 'recording'].includes(artifact.type)
            || ['.sigmf-data', '.wav', '.txt', '.bin', '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'].includes(String(artifact.file_type).toLowerCase());
        if (navigation && !fromRoute && viewable) {
            const id = artifact.path || (artifact.type === 'recording' ? `recordings/${artifact.name}` : artifact.name);
            navigation.open('artifacts', id);
            return;
        }
        const isCurrent = () => request == null || request === routeRequest.current;
        if (artifact.type === 'decoded_folder') {
            setObservationFolderDialogOpen(false);
            setReturnToObservationFolder(!navigation);
            if (artifact.pipeline === 'meteor_hrpt') {
                handleViewMeteorHrptFolder(artifact);
            } else {
                handleViewMeteorM2xLrptFolder(artifact);
            }
            return;
        }
        // Grouped IQ captures already arrive as complete recording payloads, so
        // they open the standalone Recording Details dialog as-is.
        if (artifact.type === 'recording') {
            // The observation dialog is rendered after RecordingDialog. Close it
            // first so its modal backdrop cannot cover the waterfall viewer.
            setObservationFolderDialogOpen(false);
            setReturnToObservationFolder(!navigation);
            setSelectedItem({ ...artifact, displayName: artifact.name });
            setDetailsOpen(true);
            return;
        }

        const fileType = String(artifact.file_type || '').toLowerCase();
        const path = String(artifact.path || '');
        const baseItem = {
            ...artifact,
            filename: artifact.name,
            displayName: artifact.name,
            created: parentFolder?.created,
            modified: parentFolder?.modified,
        };

        // The bundle is only a container: once an artifact is selected it must
        // continue into the same specialised viewer used by standalone files.
        // Grouping covers captures under recordings/, so this only handles a
        // stray SigMF pair stored elsewhere in the bundle.
        if (fileType === '.sigmf-data') {
            let metadata = {};
            const metaUrl = artifact.url.replace(/\.sigmf-data$/, '.sigmf-meta');
            try {
                const response = await fetch(metaUrl);
                if (response.ok) metadata = await response.json();
            } catch (_) {
                // Recording details remain useful even when metadata was interrupted.
            }
            if (!isCurrent()) return;
            setSelectedItem({
                ...baseItem,
                type: 'recording',
                name: artifact.name.replace(/\.sigmf-data$/, ''),
                data_file: artifact.name,
                data_size: artifact.size,
                meta_file: artifact.name.replace(/\.sigmf-data$/, '.sigmf-meta'),
                metadata: {
                    ...(metadata.global || {}),
                    start_time: metadata.global?.['gs:start_time'],
                    finalized_time: metadata.global?.['gs:finalized_time'],
                    sample_rate: metadata.global?.['core:sample_rate'],
                    target_satellite_name: metadata.global?.['gs:target_satellite_name'],
                },
                download_urls: { data: artifact.url, meta: metaUrl },
            });
            setDetailsOpen(true);
            return;
        }

        if (fileType === '.wav') {
            let metadata = {};
            try {
                const response = await fetch(artifact.url.replace(/\.wav$/, '.json'));
                if (response.ok) metadata = await response.json();
            } catch (_) {
                // The audio player can still play a WAV file without metadata.
            }
            if (!isCurrent()) return;
            setAudioFile({ ...baseItem, type: 'audio' });
            setAudioMetadata(metadata);
            setAudioDialogOpen(true);
            return;
        }

        if (fileType === '.txt' && path.startsWith('transcriptions/')) {
            setTranscriptionFile({ ...baseItem, type: 'transcription' });
            setTranscriptionDialogOpen(true);
            return;
        }

        if (path.startsWith('decoded/') && fileType === '.bin') {
            try {
                const response = await fetch(artifact.url.replace(/\.bin$/, '.json'));
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                const metadata = await response.json();
                if (!isCurrent()) return;
                setTelemetryFile({ ...baseItem, type: 'decoded' });
                setTelemetryMetadata(metadata);
                setTelemetryViewerOpen(true);
            } catch (error) {
                if (!isCurrent()) return;
                if (fromRoute) throw error;
                toast.error(`Failed to load telemetry metadata: ${error.message}`);
            }
            return;
        }

        if (['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'].includes(fileType)) {
            let metadata = artifact.metadata || null;
            if (path.startsWith('decoded/')) {
                // Decoded images can have metadata; missing metadata must not
                // prevent viewing the image. Keep version query parameters.
                const metadataUrl = artifact.url.replace(/\.(png|jpe?g|gif|bmp|webp)(?=\?|$)/i, '.json');
                try {
                    const response = await fetch(metadataUrl);
                    if (response.ok) metadata = await response.json();
                } catch (_) {
                    // The image is still usable without decoder details.
                }
            }
            if (!isCurrent()) return;
            // Hide the folder's modal while its image viewer is open, then
            // restore it on close, just as we do for grouped recordings.
            setObservationFolderDialogOpen(false);
            setReturnToObservationFolder(!navigation);
            setSelectedItem({ ...baseItem, type: 'snapshot', metadata });
            setDetailsOpen(true);
            return;
        }

        // A pasted route is a read operation; it must never launch a download
        // or a new window without another user action.
        if (fromRoute) throw new Error(t('toast.details_failed', {error: artifact.name}));
        window.open(artifact.url, '_blank', 'noopener,noreferrer');
    };

    const handleCloseDetails = () => {
        if (navigation && fileDialogs.length) return navigation.close();
        setDetailsOpen(false);
        if (returnToObservationFolder) {
            setReturnToObservationFolder(false);
            setObservationFolderDialogOpen(true);
        }
    };

    const handleCloseMeteorProduct = (setOpen) => {
        if (navigation && fileDialogs.length) return navigation.close();
        setOpen(false);
        if (returnToObservationFolder) {
            setReturnToObservationFolder(false);
            setObservationFolderDialogOpen(true);
        }
    };

    const handleOpenProcessing = (item) => {
        if (item.type !== 'recording') return;

        // Open the processing dialog with the recording data
        setProcessingRecording(item);
        setProcessingDialogOpen(true);
    };

    const handleOpenProcessingMenu = (event, item) => {
        if (item.type !== 'recording') return;
        setProcessingMenuAnchorEl(event.currentTarget);
        setProcessingMenuRecording(item);
    };

    const handleCloseProcessingMenu = () => {
        setProcessingMenuAnchorEl(null);
        setProcessingMenuRecording(null);
    };

    const handleOpenWaterfallDialog = (item) => {
        if (item.type !== 'recording') return;
        if (observationFolderDialogOpen) {
            // The observation dialog is rendered above the generation dialog.
            setObservationFolderDialogOpen(false);
            setReturnToObservationAfterWaterfall(true);
        }
        setWaterfallDialogRecording(item);
        setWaterfallTaskOptions(buildWaterfallDialogDefaults());
        setWaterfallDialogOpen(true);
    };

    const handleCloseWaterfallDialog = () => {
        setWaterfallDialogOpen(false);
        setWaterfallDialogRecording(null);
        setWaterfallTaskOptions(buildWaterfallDialogDefaults());
        if (returnToObservationAfterWaterfall) {
            setReturnToObservationAfterWaterfall(false);
            setObservationFolderDialogOpen(true);
        }
    };

    useEffect(() => {
        if (!navigation) return;
        const request = ++routeRequest.current;
        // Clear every viewer before resolving the next destination. Late
        // metadata replies cannot reopen the dialog the user just left.
        setDetailsOpen(false);
        setTelemetryViewerOpen(false);
        setAudioDialogOpen(false);
        setTranscriptionDialogOpen(false);
        setMeteorM2xLrptFolderDialogOpen(false);
        setMeteorHrptFolderDialogOpen(false);
        setObservationFolderDialogOpen(false);
        setRadiosondeFolder(null);
        setAircraftFolder(null);
        setMeshtasticFolder(null);
        setAprsFolder(null);
        setReturnToObservationFolder(false);
        setReturnToObservationAfterWaterfall(false);
        setRouteLoad(null);
        const itemDialog = fileDialogs.findLast(dialog => dialog.type === 'items');
        if (!itemDialog || !fileRouteActive) return;
        const artifactDialog = fileDialogs.at(-1)?.type === 'artifacts' ? fileDialogs.at(-1) : null;
        const load = async () => {
            setRouteLoad({key: fileRouteKey, error: null});
            try {
                const index = navigation.dialogs.indexOf(itemDialog);
                let item = navigation.seed(index).item || files.find(item => item.id === itemDialog.id);
                if (socket) item = await dispatch(fetchFileDetails({socket, id: itemDialog.id})).unwrap();
                if (request !== routeRequest.current) return;
                if (!item) throw new Error(t('toast.details_failed', {error: itemDialog.id}));
                if (artifactDialog) {
                    const artifacts = [...(item.artifacts || []), ...(item.recordings || []), ...(item.decoded_products || [])];
                    const artifact = artifacts.find(artifact => (artifact.path || (artifact.type === 'recording'
                        ? `recordings/${artifact.name}` : artifact.name)) === artifactDialog.id);
                    if (!artifact) throw new Error(t('toast.details_failed', {error: artifactDialog.id}));
                    setObservationFolder(item);
                    await handleObservationArtifact(artifact, true, request, item);
                } else {
                    await handleShowDetails(item, true, request);
                }
                if (request === routeRequest.current) setRouteLoad(null);
            } catch (error) {
                if (request === routeRequest.current) setRouteLoad({key: fileRouteKey, error: String(error.message || error)});
            }
        };
        void load();
        return () => { routeRequest.current += 1; };
        // Selection changes drive hydration. Live list updates must not reset an
        // open viewer or reinitialize a recording's playback controls.
    }, [fileRouteKey, fileRouteActive, socket, navigation?.base]);

    const handleWaterfallOptionChange = (key, value) => {
        setWaterfallTaskOptions((prev) => ({
            ...prev,
            [key]: value,
        }));
    };

    const handleGenerateWaterfall = async (item, optionsOverride = null) => {
        if (item.type !== 'recording') return false;

        if (!socket) {
            toast.error('Not connected to server');
            return false;
        }

        try {
            const recordingPath = getWaterfallRecordingPath(item);
            const kwargs = optionsOverride ? { options: optionsOverride } : {};

            const response = await dispatch(startBackgroundTask({
                socket,
                task_name: 'generate_waterfall',
                args: [recordingPath],
                kwargs,
                name: `Waterfall: ${item.name}`,
            })).unwrap();

            toast.success(`Waterfall generation started: ${response.task_id}`);
            return true;
        } catch (error) {
            console.error('Error starting waterfall task:', error);
            toast.error(`Failed to start waterfall task: ${error.message}`);
            return false;
        }
    };

    const handleSubmitWaterfallDialog = async () => {
        if (!waterfallDialogRecording) return;

        const optionsPayload = buildWaterfallTaskOptionsPayload(waterfallTaskOptions);
        const started = await handleGenerateWaterfall(waterfallDialogRecording, optionsPayload);
        if (started) {
            handleCloseWaterfallDialog();
        }
    };

    const handleToggleSelection = (item) => {
        dispatch(toggleItemSelection(item.id));
    };

    const handleSelectAll = () => {
        dispatch(selectAllItems(displayItems.map(item => item.id)));
    };

    const handleClearSelection = () => {
        dispatch(clearSelection());
    };

    const handleToggleSelectionMode = () => {
        dispatch(toggleSelectionMode());
    };

    const handleBatchDelete = () => {
        if (selectedItems.length > 0) {
            setBatchDeleteDialogOpen(true);
        }
    };

    const handleCloseBatchDeleteDialog = () => {
        if (isDeleting) return;
        setBatchDeleteDialogOpen(false);
    };

    const confirmBatchDelete = async () => {
        if (selectedItems.length > 0 && socket && !isDeleting) {
            setIsDeleting(true);
            try {
                await dispatch(deleteLibraryItems({ socket, ids: selectedItems })).unwrap();
                setBatchDeleteDialogOpen(false);
            } catch (error) {
                toast.error(t('toast.batch_delete_failed', 'Failed to delete items: {{error}}', { error }));
            } finally {
                setIsDeleting(false);
            }
        }
    };

    const isLoading = filesLoading;
    const hasError = filesError;
    // Keep the file browser shell visible while loading; only gate the results region.
    const showInitialLoading = isLoading && files.length === 0;
    const showRefreshOverlay = isLoading && files.length > 0;

    return (
        <Box sx={{ p: 2, containerType: 'inline-size', containerName: 'file-browser' }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 2, flexWrap: 'wrap' }}>
                <FileSearchInput value={search} onChange={handleSearchChange} />
                {search && !filesError && (
                    <Typography variant="body2" color="text.secondary" role="status" aria-live="polite">
                        {isLoading
                            ? t('search.searching', 'Searching…')
                            : t('search.results', { count: total, defaultValue: '{{count}} results' })}
                    </Typography>
                )}
            </Box>
            <Box sx={{
                mb: 2,
                display: 'flex',
                flexDirection: { xs: 'column', sm: 'row' },
                justifyContent: 'space-between',
                alignItems: { xs: 'stretch', sm: 'center' },
                flexWrap: 'wrap',
                gap: 2
            }}>
                <Box sx={{
                    display: 'flex',
                    flexDirection: { xs: 'column', sm: 'row' },
                    gap: 2,
                    flex: 1
                }}>
                    <FormControl size="small" sx={{ minWidth: { xs: '100%', sm: 200 } }}>
                        <InputLabel>{t('sort_by', 'Sort By')}</InputLabel>
                        <Select
                            value={sortBy}
                            label={t('sort_by', 'Sort By')}
                            onChange={handleSortChange}
                            startAdornment={<SortIcon sx={{ mr: 1, color: 'action.active' }} />}
                        >
                            <MenuItem value="latest_activity">{t('sort.latest_activity', 'Last Activity')}</MenuItem>
                            <MenuItem value="captured_at">{t('sort.captured_at', 'Date Captured')}</MenuItem>
                            <MenuItem value="completed_at">{t('sort.completed_at', 'Date Completed')}</MenuItem>
                            <MenuItem value="modified">{t('sort.modified', 'Date Modified')}</MenuItem>
                            <MenuItem value="name">{t('sort.name', 'Name')}</MenuItem>
                            <MenuItem value="size">{t('sort.size', 'Size')}</MenuItem>
                            <MenuItem value="sample_rate">{t('sort.sample_rate', 'Sample Rate')}</MenuItem>
                        </Select>
                    </FormControl>

                    <FileTypeFilter
                        filters={filters}
                        onToggle={(filter) => dispatch(toggleFilter(filter))}
                        onSetAll={(enabled) => dispatch(setAllFilters(enabled))}
                    />
                </Box>

                <Box sx={{
                    display: 'flex',
                    gap: 1,
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    justifyContent: { xs: 'space-between', sm: 'flex-end' }
                }}>
                    <Box sx={{ display: 'flex', gap: 0 }}>
                        <IconButton
                            size="small"
                            aria-label={t('view_mode.card', 'Card view')}
                            aria-pressed={viewMode === 'card'}
                            onClick={() => dispatch(setViewMode('card'))}
                            sx={{
                                border: 1,
                                borderColor: viewMode === 'card' ? 'primary.main' : 'divider',
                                borderRadius: '4px 0 0 4px',
                                backgroundColor: viewMode === 'card' ? 'primary.main' : 'transparent',
                                color: viewMode === 'card' ? 'primary.contrastText' : 'text.secondary',
                                minWidth: 40,
                                minHeight: 40,
                                '&:hover': {
                                    backgroundColor: viewMode === 'card' ? 'primary.dark' : 'action.hover',
                                }
                            }}
                        >
                            <ViewModuleIcon fontSize="small" />
                        </IconButton>
                        <IconButton
                            size="small"
                            aria-label={t('view_mode.table', 'Table view')}
                            aria-pressed={viewMode === 'table'}
                            onClick={() => dispatch(setViewMode('table'))}
                            sx={{
                                border: 1,
                                borderColor: viewMode === 'table' ? 'primary.main' : 'divider',
                                borderRadius: '0 4px 4px 0',
                                borderLeft: 0,
                                backgroundColor: viewMode === 'table' ? 'primary.main' : 'transparent',
                                color: viewMode === 'table' ? 'primary.contrastText' : 'text.secondary',
                                minWidth: 40,
                                minHeight: 40,
                                '&:hover': {
                                    backgroundColor: viewMode === 'table' ? 'primary.dark' : 'action.hover',
                                }
                            }}
                        >
                            <ViewListIcon fontSize="small" />
                        </IconButton>
                    </Box>
                    <ResponsiveActionButton
                        variant="outlined"
                        size="small"
                        startIcon={sortOrder === 'asc' ? <ArrowUpwardIcon /> : <ArrowDownwardIcon />}
                        onClick={() => dispatch(toggleSortOrder())}
                        compactQuery={TOOLBAR_COMPACT_QUERY}
                        label={sortOrder === 'asc' ? t('sort_order.ascending', 'Ascending') : t('sort_order.descending', 'Descending')}
                    />
                    <ResponsiveActionButton
                        variant={selectionMode ? "contained" : "outlined"}
                        size="small"
                        startIcon={selectionMode ? <CheckBoxIcon /> : <CheckBoxOutlineBlankIcon />}
                        onClick={handleToggleSelectionMode}
                        aria-pressed={selectionMode}
                        compactQuery={TOOLBAR_COMPACT_QUERY}
                        label={selectionMode ? t('selection.exit', 'Exit Select') : t('selection.select', 'Select')}
                    />
                    <ResponsiveActionButton
                        variant="outlined"
                        size="small"
                        startIcon={<RefreshIcon />}
                        onClick={handleRefresh}
                        compactQuery={TOOLBAR_COMPACT_QUERY}
                        label={t('refresh', 'Refresh')}
                    />
                    <ResponsiveActionButton
                        variant="outlined"
                        size="small"
                        startIcon={<CleaningServicesIcon />}
                        onClick={() => setPurgeDialogOpen(true)}
                        compactQuery={TOOLBAR_COMPACT_QUERY}
                        label={t('purge_dialog.button', { defaultValue: 'Purge' })}
                    />
                </Box>
            </Box>

            {/* Bulk Action Toolbar */}
            {selectionMode && (
                <Box sx={{
                    mb: 2,
                    p: 2,
                    backgroundColor: 'primary.main',
                    color: 'primary.contrastText',
                    borderRadius: 1,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 2
                }}>
                    <Typography variant="body1" sx={{ fontWeight: 600 }}>
                        {selectedItems.length === 0
                            ? t('selection.no_items', 'No items selected')
                            : t('selection.count', '{{count}} item(s) selected', { count: selectedItems.length })
                        }
                    </Typography>
                    <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                        <CapsButton
                            variant="outlined"
                            size="small"
                            startIcon={<SelectAllIcon />}
                            onClick={handleSelectAll}
                            disabled={selectedItems.length === displayItems.length}
                            sx={{
                                color: 'primary.contrastText',
                                borderColor: 'primary.contrastText',
                                '&:hover': {
                                    borderColor: 'primary.contrastText',
                                    backgroundColor: 'rgba(255, 255, 255, 0.1)',
                                }
                            }}
                        >
                            {t('selection.select_all', 'Select All')}
                        </CapsButton>
                        <CapsButton
                            variant="outlined"
                            size="small"
                            startIcon={<DeselectIcon />}
                            onClick={handleClearSelection}
                            disabled={selectedItems.length === 0}
                            sx={{
                                color: 'primary.contrastText',
                                borderColor: 'primary.contrastText',
                                '&:hover': {
                                    borderColor: 'primary.contrastText',
                                    backgroundColor: 'rgba(255, 255, 255, 0.1)',
                                }
                            }}
                        >
                            {t('selection.clear', 'Clear')}
                        </CapsButton>
                        <CapsButton
                            variant="contained"
                            size="small"
                            color="error"
                            startIcon={<DeleteIcon />}
                            onClick={handleBatchDelete}
                            disabled={selectedItems.length === 0}
                        >
                            {t('selection.delete', 'Delete Selected')}
                        </CapsButton>
                    </Box>
                </Box>
            )}

            {/* Storage Information */}
            {diskUsage && diskUsage.total > 0 && (
                <Box sx={{ mb: 2, p: 2, backgroundColor: 'background.paper', borderRadius: 1, border: 1, borderColor: 'divider' }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', mb: 1 }}>
                        <StorageIcon sx={{ mr: 1, color: 'text.secondary' }} />
                        <Typography variant="body2" color="text.secondary">
                            {t('filebrowser_main.storage', { defaultValue: 'Storage:' })} {formatBytes(diskUsage.used)} {t('filebrowser_main.used_of', { defaultValue: 'used of' })} {formatBytes(diskUsage.total)} ({Math.round((diskUsage.used / diskUsage.total) * 100)}%)
                        </Typography>
                        <Typography variant="body2" color="text.secondary" sx={{ ml: 'auto' }}>
                            {formatBytes(diskUsage.available)} available
                            {files.length > 0 && (
                                <Typography component="span" variant="caption" color="text.disabled" sx={{ ml: 1 }}>
                                    ({files.filter(f => f.type === 'recording').length}R / {files.filter(f => f.type === 'snapshot').length}S / {files.filter(f => f.type === 'decoded').length}D / {files.filter(f => f.type === 'audio').length}A)
                                </Typography>
                            )}
                        </Typography>
                    </Box>
                    <LinearProgress
                        variant="determinate"
                        value={(diskUsage.used / diskUsage.total) * 100}
                        sx={{
                            height: 8,
                            borderRadius: 1,
                            backgroundColor: 'action.hover',
                            '& .MuiLinearProgress-bar': {
                                backgroundColor: diskUsage.used / diskUsage.total > 0.9 ? 'error.main' : diskUsage.used / diskUsage.total > 0.7 ? 'warning.main' : 'primary.main',
                            },
                        }}
                    />
                </Box>
            )}

            {hasError && (
                <Alert severity="error" sx={{ mb: 2 }}>
                    {filesError}
                </Alert>
            )}

            <Box sx={{ position: 'relative', minHeight: 320 }}>
                {showInitialLoading ? (
                    <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: 320 }}>
                        <CircularProgress />
                    </Box>
                ) : displayItems.length === 0 ? (
                    <Box sx={{ textAlign: 'center', py: 8 }}>
                        <Typography variant="h6" color="text.secondary" gutterBottom>
                            {t('no_files.title', 'No files found')}
                        </Typography>
                        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                            {!Object.values(filters).some(Boolean)
                                ? t('no_files.message_filter', 'Enable at least one filter to see files')
                                : search
                                    ? t('search.no_results', { query: search, defaultValue: 'No files match “{{query}}”.' })
                                    : t('no_files.message_empty', 'Take snapshots or record IQ data from the waterfall view')}
                        </Typography>
                        {search && (
                            <CapsButton variant="outlined" onClick={() => dispatch(setSearch(''))} sx={{ mr: 1 }}>
                                {t('search.clear', 'Clear search')}
                            </CapsButton>
                        )}
                        <CapsButton
                            variant="outlined"
                            startIcon={<RefreshIcon />}
                            onClick={handleRefresh}
                        >
                            {t('refresh', 'Refresh')}
                        </CapsButton>
                    </Box>
                ) : viewMode === 'table' ? (
                    <FileTableView
                        filesByDay={filesByDay}
                        columnVisibility={tableColumnVisibility}
                        headerActions={<FileColumnSelector
                            visibility={tableColumnVisibility}
                            onChange={visibility => dispatch(setTableColumnVisibility(visibility))}
                            sortBy={sortBy}
                            compactQuery={TOOLBAR_COMPACT_QUERY}
                        />}
                        sortBy={sortBy}
                        selectionMode={selectionMode}
                        selectedItems={selectedItems}
                        onToggleSelection={handleToggleSelection}
                        onShowDetails={handleShowDetails}
                        onDownload={setItemToDownload}
                        onDelete={handleDelete}
                        onProcessingMenu={handleOpenProcessingMenu}
                        timezone={timezone}
                    />
                ) : (
                <Box sx={{
                    display: 'grid',
                    // Responsive columns: mobile→1, tablet→2–3, desktop→4–5
                    gridTemplateColumns: {
                        xs: 'repeat(1, minmax(0, 1fr))',
                        sm: 'repeat(2, minmax(0, 1fr))',
                        md: 'repeat(5, minmax(0, 1fr))',
                        lg: 'repeat(5, minmax(0, 1fr))',
                        xl: 'repeat(5, minmax(0, 1fr))',
                    },
                    gap: 2
                }}>
                        {displayItems.map((item) => {
                        const isRecording = item.type === 'recording';
                        const isAprsDecodedFile = item.type === 'decoded'
                            && String(item.decoder_type || '').toLowerCase() === 'aprs';
                        const key = item.id;
                        const isSelected = selectedItems.includes(item.id);
                        const isGeneratingWaterfall = isWaterfallRunningForItem(item, runningWaterfallPaths);

                        return (
                            <Card
                                key={key}
                                sx={{
                                    cursor: 'pointer',
                                    position: 'relative',
                                    border: selectionMode && isSelected ? 2 : 0,
                                    borderColor: 'primary.main',
                                    '&:hover': {
                                        boxShadow: 4,
                                    },
                                }}
                                onClick={() => selectionMode ? handleToggleSelection(item) : handleShowDetails(item)}
                            >
                                    {item.image ? (
                                        <Box sx={{ position: 'relative' }}>
                                            {item.type === 'decoded_folder' ? (
                                                <DecodedFolderThumbnail
                                                    image={item.image}
                                                    alt={item.displayName}
                                                />
                                            ) : (
                                                <CardMedia
                                                    component="img"
                                                    height="200"
                                                    image={item.image}
                                                    alt={item.displayName}
                                                    loading="lazy"
                                                    decoding="async"
                                                    sx={{
                                                        objectFit: 'cover',
                                                    }}
                                                />
                                            )}
                                            {isGeneratingWaterfall && <WaterfallGenerationOverlay />}
                                            {/* Selection checkbox overlay (top-left when in selection mode) */}
                                            {selectionMode && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        left: 8,
                                                        backgroundColor: isSelected ? 'primary.main' : 'rgba(255, 255, 255, 0.9)',
                                                        borderRadius: 1,
                                                        width: 32,
                                                        height: 32,
                                                        display: 'flex',
                                                        alignItems: 'center',
                                                        justifyContent: 'center',
                                                        zIndex: 10,
                                                    }}
                                                >
                                                    {isSelected ? (
                                                        <CheckBoxIcon sx={{ color: 'primary.contrastText', fontSize: 24 }} />
                                                    ) : (
                                                        <CheckBoxOutlineBlankIcon sx={{ color: 'text.secondary', fontSize: 24 }} />
                                                    )}
                                                </Box>
                                            )}
                                            {/* Type icon overlay (top-left) - hidden in selection mode */}
                                            {!selectionMode && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        left: 8,
                                                        backgroundColor: 'rgba(0, 0, 0, 0.6)',
                                                        borderRadius: '50%',
                                                        width: 32,
                                                        height: 32,
                                                        display: 'flex',
                                                        alignItems: 'center',
                                                        justifyContent: 'center',
                                                    }}
                                                >
                                                    {isRecording ? (
                                                        <FiberManualRecordIcon
                                                            sx={{
                                                                color: item.recording_in_progress ? 'error.main' : 'error.main',
                                                                fontSize: 20,
                                                                animation: item.recording_in_progress ? 'pulse 2s infinite' : 'none',
                                                                '@keyframes pulse': {
                                                                    '0%, 100%': { opacity: 1 },
                                                                    '50%': { opacity: 0.4 },
                                                                },
                                                            }}
                                                        />
                                                    ) : item.type === 'decoded_folder' ? (
                                                        <CaptureBundleIcon item={item} sx={{ fontSize: 20 }} />
                                                    ) : item.type === 'decoded' ? (
                                                        item.url?.endsWith('.png') ? (
                                                            <ImageIcon sx={{ color: 'success.main', fontSize: 20 }} />
                                                        ) : (
                                                            <InsertDriveFileIcon sx={{ color: 'success.main', fontSize: 20 }} />
                                                        )
                                                    ) : item.type === 'audio' ? (
                                                        <AudiotrackIcon sx={{ color: 'info.main', fontSize: 20 }} />
                                                    ) : item.type === 'transcription' ? (
                                                        <SubjectIcon sx={{ color: 'secondary.main', fontSize: 20 }} />
                                                    ) : (
                                                        <CameraAltIcon sx={{ color: 'primary.main', fontSize: 20 }} />
                                                    )}
                                                </Box>
                                            )}
                                            {/* Recording in progress badge (top-right) */}
                                            {isRecording && item.recording_in_progress && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        right: 8,
                                                        backgroundColor: 'error.main',
                                                        borderRadius: 1,
                                                        px: 1,
                                                        py: 0.5,
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            color: 'white',
                                                            fontWeight: 600,
                                                            fontSize: '0.7rem',
                                                            textTransform: 'uppercase',
                                                            letterSpacing: '0.5px',
                                                        }}
                                                    >
                                                        {t('recording.in_progress', 'Recording')}
                                                    </Typography>
                                                </Box>
                                            )}
                                            {/* Duration overlay (bottom-left) - only for recordings */}
                                            {isRecording && item.metadata?.start_time && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        bottom: 8,
                                                        left: 8,
                                                        backgroundColor: 'rgba(0, 0, 0, 0.7)',
                                                        borderRadius: 1,
                                                        px: 0.5,
                                                        pt: 0.125,
                                                        pb: 0.25,
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            color: 'white',
                                                            fontWeight: 500,
                                                            fontSize: '0.75rem',
                                                            fontFamily: 'monospace',
                                                        }}
                                                    >
                                                        {formatDuration(item.metadata.start_time, item.metadata.finalized_time)}
                                                    </Typography>
                                                </Box>
                                            )}
                                            {/* Date overlay (bottom-right) */}
                                            <Box
                                                sx={{
                                                    position: 'absolute',
                                                    bottom: 8,
                                                    right: 8,
                                                    backgroundColor: 'rgba(0, 0, 0, 0.7)',
                                                    borderRadius: 1,
                                                    px: 0.5,
                                                    pt: 0.125,
                                                    pb: 0.25,
                                                }}
                                            >
                                                <Typography
                                                    variant="caption"
                                                    sx={{
                                                        color: 'white',
                                                        fontWeight: 500,
                                                        fontSize: '0.75rem',
                                                    }}
                                                >
                                                    {formatRelativeTime(getFileBrowserDate(item, sortBy))}
                                                </Typography>
                                            </Box>
                                        </Box>
                                    ) : (
                                        /* Placeholder for recordings without snapshots */
                                        <Box
                                            sx={{
                                                height: 200,
                                                display: 'flex',
                                                flexDirection: 'column',
                                                alignItems: 'center',
                                                justifyContent: 'center',
                                                backgroundColor: (isRecording && item.recording_in_progress) || item.audioRecordingInProgress
                                                    ? 'rgba(244, 67, 54, 0.1)'
                                                    : 'action.hover',
                                                position: 'relative',
                                            }}
                                        >
                                            {/* Selection checkbox overlay (top-left when in selection mode) */}
                                            {selectionMode && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        left: 8,
                                                        backgroundColor: isSelected ? 'primary.main' : 'rgba(255, 255, 255, 0.9)',
                                                        borderRadius: 1,
                                                        width: 32,
                                                        height: 32,
                                                        display: 'flex',
                                                        alignItems: 'center',
                                                        justifyContent: 'center',
                                                        zIndex: 10,
                                                    }}
                                                >
                                                    {isSelected ? (
                                                        <CheckBoxIcon sx={{ color: 'primary.contrastText', fontSize: 24 }} />
                                                    ) : (
                                                        <CheckBoxOutlineBlankIcon sx={{ color: 'text.secondary', fontSize: 24 }} />
                                                    )}
                                                </Box>
                                            )}
                                            {(isRecording && item.recording_in_progress) || item.audioRecordingInProgress ? (
                                                <>
                                                    {item.audioRecordingInProgress ? (
                                                        <AudiotrackIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'error.main',
                                                                mb: 1,
                                                                animation: 'pulse 2s infinite',
                                                                '@keyframes pulse': {
                                                                    '0%, 100%': { opacity: 0.6 },
                                                                    '50%': { opacity: 1 },
                                                                },
                                                            }}
                                                        />
                                                    ) : (
                                                        <RadioIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'error.main',
                                                                mb: 1,
                                                                animation: 'pulse 2s infinite',
                                                                '@keyframes pulse': {
                                                                    '0%, 100%': { opacity: 0.6 },
                                                                    '50%': { opacity: 1 },
                                                                },
                                                            }}
                                                        />
                                                    )}
                                                    <Typography variant="h6" sx={{ color: 'error.main', fontWeight: 600 }}>
                                                        {item.audioRecordingInProgress
                                                            ? t('audio.in_progress_message', 'Audio Recording in Progress')
                                                            : t('recording.in_progress_message', 'Recording in Progress')
                                                        }
                                                    </Typography>
                                                    <Typography variant="caption" sx={{ color: 'text.secondary', mt: 1 }}>
                                                        {item.audioRecordingInProgress
                                                            ? `VFO ${item.vfo_number} - ${item.demodulator_type}`
                                                            : t('recording.snapshot_message', 'Waterfall snapshot will be saved on stop')
                                                        }
                                                    </Typography>
                                                </>
                                            ) : (
                                                <>
                                                    {isRecording ? (
                                                        <FiberManualRecordIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'text.disabled',
                                                                mb: 1,
                                                            }}
                                                        />
                                                    ) : item.type === 'decoded_folder' ? (
                                                        <CaptureBundleIcon
                                                            item={item}
                                                            sx={{
                                                                fontSize: 80,
                                                                mb: 1,
                                                            }}
                                                        />
                                                    ) : item.type === 'decoded' ? (
                                                        item.url?.endsWith('.png') ? (
                                                            <ImageIcon
                                                                sx={{
                                                                    fontSize: 80,
                                                                    color: 'success.main',
                                                                    mb: 1,
                                                                }}
                                                            />
                                                        ) : (
                                                            <InsertDriveFileIcon
                                                                sx={{
                                                                    fontSize: 80,
                                                                    color: 'success.main',
                                                                    mb: 1,
                                                                }}
                                                            />
                                                        )
                                                    ) : item.type === 'audio' ? (
                                                        <AudiotrackIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'info.main',
                                                                mb: 1,
                                                            }}
                                                        />
                                                    ) : item.type === 'transcription' ? (
                                                        <SubjectIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'secondary.main',
                                                                mb: 1,
                                                            }}
                                                        />
                                                    ) : (
                                                        <CameraAltIcon
                                                            sx={{
                                                                fontSize: 80,
                                                                color: 'text.disabled',
                                                                mb: 1,
                                                            }}
                                                        />
                                                    )}
                                                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                                                        {item.type === 'decoded_folder'
                                                            ? getDecodedFolderDescription(item)
                                                            : item.type === 'decoded'
                                                            ? (item.decoder_type ? `${item.decoder_type} file` : 'Decoded file')
                                                            : item.type === 'audio'
                                                            ? (item.demodulator_type ? `${item.demodulator_type} audio` : 'Audio recording')
                                                            : item.type === 'transcription'
                                                            ? (item.provider ? `${item.provider} transcription` : 'Transcription')
                                                            : 'No snapshot available'}
                                                    </Typography>
                                                </>
                                            )}
                                            {/* Type icon overlay (top-left) - hidden in selection mode */}
                                            {!selectionMode && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        left: 8,
                                                        backgroundColor: 'rgba(0, 0, 0, 0.6)',
                                                        borderRadius: '50%',
                                                        width: 32,
                                                        height: 32,
                                                        display: 'flex',
                                                        alignItems: 'center',
                                                        justifyContent: 'center',
                                                    }}
                                                >
                                                    {isRecording ? (
                                                        <FiberManualRecordIcon
                                                            sx={{
                                                                color: item.recording_in_progress ? 'error.main' : 'error.main',
                                                                fontSize: 20,
                                                                animation: item.recording_in_progress ? 'pulse 2s infinite' : 'none',
                                                                '@keyframes pulse': {
                                                                    '0%, 100%': { opacity: 1 },
                                                                    '50%': { opacity: 0.4 },
                                                                },
                                                            }}
                                                        />
                                                    ) : item.type === 'decoded_folder' ? (
                                                        <CaptureBundleIcon item={item} sx={{ fontSize: 20 }} />
                                                    ) : item.type === 'decoded' ? (
                                                        item.url?.endsWith('.png') ? (
                                                            <ImageIcon sx={{ color: 'success.main', fontSize: 20 }} />
                                                        ) : (
                                                            <InsertDriveFileIcon sx={{ color: 'success.main', fontSize: 20 }} />
                                                        )
                                                    ) : item.type === 'audio' ? (
                                                        <AudiotrackIcon sx={{ color: 'info.main', fontSize: 20 }} />
                                                    ) : item.type === 'transcription' ? (
                                                        <SubjectIcon sx={{ color: 'secondary.main', fontSize: 20 }} />
                                                    ) : (
                                                        <CameraAltIcon sx={{ color: 'primary.main', fontSize: 20 }} />
                                                    )}
                                                </Box>
                                            )}
                                            {/* Recording badge (top-right) */}
                                            {((isRecording && item.recording_in_progress) || item.audioRecordingInProgress) && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        top: 8,
                                                        right: 8,
                                                        backgroundColor: 'error.main',
                                                        borderRadius: 1,
                                                        px: 1,
                                                        py: 0.5,
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            color: 'white',
                                                            fontWeight: 600,
                                                            fontSize: '0.7rem',
                                                            textTransform: 'uppercase',
                                                            letterSpacing: '0.5px',
                                                        }}
                                                    >
                                                        {item.audioRecordingInProgress
                                                            ? t('audio.in_progress', 'Recording Audio')
                                                            : t('recording.in_progress', 'Recording')
                                                        }
                                                    </Typography>
                                                </Box>
                                            )}
                                            {/* Duration overlay (bottom-left) */}
                                            {isRecording && item.metadata?.start_time && (
                                                <Box
                                                    sx={{
                                                        position: 'absolute',
                                                        bottom: 8,
                                                        left: 8,
                                                        backgroundColor: 'rgba(0, 0, 0, 0.7)',
                                                        borderRadius: 1,
                                                        px: 0.5,
                                                        pt: 0.125,
                                                        pb: 0.25,
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            color: 'white',
                                                            fontWeight: 500,
                                                            fontSize: '0.75rem',
                                                            fontFamily: 'monospace',
                                                        }}
                                                    >
                                                        {formatDuration(item.metadata.start_time, item.recording_in_progress ? null : item.metadata.finalized_time)}
                                                    </Typography>
                                                </Box>
                                            )}
                                            {/* Date overlay (bottom-right) */}
                                            <Box
                                                sx={{
                                                    position: 'absolute',
                                                    bottom: 8,
                                                    right: 8,
                                                    backgroundColor: 'rgba(0, 0, 0, 0.7)',
                                                    borderRadius: 1,
                                                    px: 0.5,
                                                    pt: 0.125,
                                                    pb: 0.25,
                                                }}
                                            >
                                                <Typography
                                                    variant="caption"
                                                    sx={{
                                                        color: 'white',
                                                        fontWeight: 500,
                                                        fontSize: '0.75rem',
                                                    }}
                                                >
                                                    {formatRelativeTime(getFileBrowserDate(item, sortBy))}
                                                </Typography>
                                            </Box>
                                        </Box>
                                    )}
                                    <CardContent sx={{ pb: 1 }}>
                                        <Tooltip title={item.displayName}>
                                            <Typography
                                                variant="body2"
                                                sx={{
                                                    fontFamily: 'monospace',
                                                    overflow: 'hidden',
                                                    textOverflow: 'ellipsis',
                                                    whiteSpace: 'nowrap',
                                                }}
                                            >
                                                {item.displayName}
                                            </Typography>
                                        </Tooltip>
                                        <FileSearchMatch item={item} />
                                        {isRecording ? (
                                            item.metadata?.description && (
                                                <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                    {item.metadata.description}
                                                </Typography>
                                            )
                                        ) : item.type === 'decoded_folder' ? (
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                {getDecodedFolderDescription(item)}
                                            </Typography>
                                        ) : item.type === 'decoded' ? (
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                {item.decoder_type ? `${item.decoder_type} decoded output` : 'Decoded file'}
                                            </Typography>
                                        ) : item.type === 'audio' ? (
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                {item.demodulator_type ? `${item.demodulator_type} audio recording` : 'Audio recording'}
                                                {item.vfo_number && ` - VFO ${item.vfo_number}`}
                                            </Typography>
                                        ) : item.type === 'transcription' ? (
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                {item.provider ? `${item.provider} transcription` : 'Transcription'}
                                                {item.vfo_number && ` - VFO ${item.vfo_number}`}
                                                {item.language && ` - ${item.language}`}
                                            </Typography>
                                        ) : (
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
                                                {t('snapshot.description', 'Ground Station Waterfall Snapshot')}
                                            </Typography>
                                        )}
                                        <Box sx={{ display: 'flex', gap: 0.5, mt: 1, flexWrap: 'wrap' }}>
                                            <CaptureBundleBadge item={item} />
                                            <Chip
                                                label={formatBytes(item.data_size || item.size)}
                                                size="small"
                                                variant="outlined"
                                                sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                            />
                                            {isRecording && item.metadata?.sample_rate && (
                                                <Chip
                                                    label={`${(item.metadata.sample_rate / 1e6).toFixed(2)} MHz`}
                                                    size="small"
                                                    variant="outlined"
                                                    color="primary"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {isRecording && item.metadata?.target_satellite_name && (
                                                <Chip
                                                    label={item.metadata.target_satellite_name}
                                                    size="small"
                                                    variant="outlined"
                                                    color="secondary"
                                                    icon={<SatelliteAltIcon />}
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, '& .MuiChip-icon': { fontSize: '0.85rem' } }}
                                                />
                                            )}
                                            {isRecording && item.duration && (
                                                <Chip
                                                    label={item.duration}
                                                    size="small"
                                                    variant="outlined"
                                                    color="error"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, fontFamily: 'monospace' }}
                                                />
                                            )}
                                            {!isRecording && item.width && item.height && (
                                                <Chip
                                                    label={`${item.width}×${item.height}`}
                                                    size="small"
                                                    variant="outlined"
                                                    color="primary"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'decoded_folder' && Number(item.image_count) > 0 && (
                                                <Chip
                                                    label={`${item.image_count} images`}
                                                    size="small"
                                                    variant="outlined"
                                                    color="success"
                                                    icon={<ImageIcon />}
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, '& .MuiChip-icon': { fontSize: '0.85rem' } }}
                                                />
                                            )}
                                            {item.folder_kind === 'radiosonde' && item.model && <Chip
                                                label={item.model} size="small" color="info" variant="outlined"
                                                sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                            />}
                                            {item.folder_kind === 'observation' && (
                                                <>
                                                    {item.observation_in_progress && (
                                                        <Chip
                                                            label={t('filebrowser_main.in_progress', { defaultValue: 'In progress' })}
                                                            size="small"
                                                            color="warning"
                                                            sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                        />
                                                    )}
                                                    <Chip
                                                        label={`${item.artifact_count || 0} files`}
                                                        size="small"
                                                        variant="outlined"
                                                        color="info"
                                                        sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                    />
                                                </>
                                            )}
                                            {item.type === 'decoded_folder' && item.satellite_name && (
                                                <Chip
                                                    label={item.satellite_name}
                                                    size="small"
                                                    variant="outlined"
                                                    color="secondary"
                                                    icon={<SatelliteAltIcon />}
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, '& .MuiChip-icon': { fontSize: '0.85rem' } }}
                                                />
                                            )}
                                            {item.type === 'decoded_folder' && item.folder_kind !== 'observation' && item.pipeline && (
                                                <Chip
                                                    label={item.pipeline.toUpperCase()}
                                                    size="small"
                                                    variant="outlined"
                                                    color="info"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'decoded' && item.decoder_type && (
                                                <Chip
                                                    label={item.decoder_type}
                                                    size="small"
                                                    variant="outlined"
                                                    color="success"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {['decoded', 'snapshot'].includes(item.type)
                                                && item.satellite_name
                                                && (!isAprsDecodedFile || item.satellite_norad_id) && (
                                                <Chip
                                                    label={item.satellite_name}
                                                    size="small"
                                                    variant="outlined"
                                                    color="secondary"
                                                    icon={<SatelliteAltIcon />}
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, '& .MuiChip-icon': { fontSize: '0.85rem' } }}
                                                />
                                            )}
                                            {isAprsDecodedFile && item.source_callsign && (
                                                <Chip
                                                    label={item.source_callsign}
                                                    size="small"
                                                    variant="outlined"
                                                    color="secondary"
                                                    icon={<CellTowerIcon />}
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, '& .MuiChip-icon': { fontSize: '0.85rem' } }}
                                                />
                                            )}
                                            {item.type === 'audio' && item.demodulator_type && (
                                                <Chip
                                                    label={item.demodulator_type}
                                                    size="small"
                                                    variant="outlined"
                                                    color="info"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'audio' && item.duration_seconds && (
                                                <Chip
                                                    label={`${Math.floor(item.duration_seconds / 60)}:${String(Math.floor(item.duration_seconds % 60)).padStart(2, '0')}`}
                                                    size="small"
                                                    variant="outlined"
                                                    color="error"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 }, fontFamily: 'monospace' }}
                                                />
                                            )}
                                            {item.type === 'audio' && item.vfo_number && (
                                                <Chip
                                                    label={`VFO ${item.vfo_number}`}
                                                    size="small"
                                                    variant="outlined"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'transcription' && item.provider && (
                                                <Chip
                                                    label={item.provider}
                                                    size="small"
                                                    variant="outlined"
                                                    color="secondary"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'transcription' && item.vfo_number && (
                                                <Chip
                                                    label={`VFO ${item.vfo_number}`}
                                                    size="small"
                                                    variant="outlined"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'transcription' && item.language && (
                                                <Chip
                                                    label={`${getLanguageFlag(item.language)} ${item.language.toUpperCase()}`}
                                                    size="small"
                                                    variant="outlined"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                            {item.type === 'transcription' && item.translate_to && (
                                                <Chip
                                                    label={`${getLanguageFlag(item.translate_to)} ${item.translate_to.toUpperCase()}`}
                                                    size="small"
                                                    variant="outlined"
                                                    color="info"
                                                    sx={{ height: '20px', fontSize: '0.65rem', '& .MuiChip-label': { px: 0.75 } }}
                                                />
                                            )}
                                        </Box>
                                        <Tooltip title={isFileBrowserDateApproximate(item, sortBy) ? t('dates.approximate', 'Capture date estimated from file modification time') : ''}>
                                            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                                                {isFileBrowserDateApproximate(item, sortBy) && '≈ '}
                                                {getFileBrowserDate(item, sortBy) ? formatDate(getFileBrowserDate(item, sortBy)) : '—'}
                                            </Typography>
                                        </Tooltip>
                                    </CardContent>
                                    <CardActions sx={{ pt: 0 }} onClick={(e) => e.stopPropagation()}>
                                        <Tooltip title={t('actions.view_details', 'View Details')}>
                                            <IconButton
                                                size="small"
                                                onClick={() => handleShowDetails(item)}
                                            >
                                                <InfoIcon fontSize="small" />
                                            </IconButton>
                                        </Tooltip>
                                        <Tooltip title={t('actions.download', 'Download')}>
                                            <IconButton
                                                size="small"
                                                onClick={() => setItemToDownload(item)}
                                            >
                                                <DownloadIcon fontSize="small" />
                                            </IconButton>
                                        </Tooltip>
                                        {item.type === 'recording' && (
                                            <Tooltip title={t('filebrowser_main.recording_actions', { defaultValue: 'Recording Actions' })}>
                                                <IconButton
                                                    size="small"
                                                    color="primary"
                                                    onClick={(event) => handleOpenProcessingMenu(event, item)}
                                                >
                                                    <BuildIcon fontSize="small" />
                                                </IconButton>
                                            </Tooltip>
                                        )}
                                        <Tooltip title={t('actions.delete', 'Delete')}>
                                            <IconButton
                                                size="small"
                                                color="error"
                                                onClick={() => handleDelete(item)}
                                            >
                                                <DeleteIcon fontSize="small" />
                                            </IconButton>
                                        </Tooltip>
                                    </CardActions>
                                </Card>
                        );
                        })}
                    </Box>
                )}
                {showRefreshOverlay && (
                    <Box
                        sx={{
                            position: 'absolute',
                            inset: 0,
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            backgroundColor: (theme) => (theme.palette.mode === 'dark' ? 'rgba(0, 0, 0, 0.36)' : 'rgba(255, 255, 255, 0.56)'),
                            backdropFilter: 'blur(1px)',
                            borderRadius: 1,
                            pointerEvents: 'none',
                            zIndex: 2,
                        }}
                    >
                        <CircularProgress size={28} />
                    </Box>
                )}
            </Box>

            {/* Pagination Controls */}
            {total > pageSize && (
                <Box sx={{ display: 'flex', justifyContent: 'center', mt: 3 }}>
                    <Pagination
                        count={Math.ceil(total / pageSize)}
                        page={page}
                        onChange={handlePageChange}
                        color="primary"
                        showFirstButton
                        showLastButton
                    />
                </Box>
            )}

            <Menu
                anchorEl={processingMenuAnchorEl}
                open={Boolean(processingMenuAnchorEl)}
                onClose={handleCloseProcessingMenu}
                anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
                transformOrigin={{ vertical: 'top', horizontal: 'right' }}
            >
                <MenuItem
                    onClick={() => {
                        const target = processingMenuRecording;
                        handleCloseProcessingMenu();
                        if (target) {
                            handleOpenWaterfallDialog(target);
                        }
                    }}
                >
                    <ListItemIcon>
                        <ImageIcon fontSize="small" />
                    </ListItemIcon>
                    <ListItemText primary="Generate Waterfall Image" />
                </MenuItem>
                <MenuItem
                    onClick={() => {
                        const target = processingMenuRecording;
                        handleCloseProcessingMenu();
                        if (target) {
                            handleOpenProcessing(target);
                        }
                    }}
                >
                    <ListItemIcon>
                        <BuildIcon fontSize="small" />
                    </ListItemIcon>
                    <ListItemText primary={t('actions.process_iq_recording', 'Process IQ Recording')} />
                </MenuItem>
            </Menu>

            <Dialog
                open={waterfallDialogOpen}
                onClose={handleCloseWaterfallDialog}
                maxWidth="sm"
                fullWidth
            >
                <DialogTitle>{t('filebrowser_main.generate_waterfall_image', { defaultValue: 'Generate Waterfall Image' })}</DialogTitle>
                <DialogContent
                    sx={{
                        display: 'grid',
                        gap: 2,
                        '&.MuiDialogContent-root:first-of-type': {
                            pt: 3,
                        },
                    }}
                >
                    <Typography variant="body2" color="text.secondary">
                        {t('filebrowser_main.recording', { defaultValue: 'Recording:' })} {waterfallDialogRecording?.name || ''}
                    </Typography>

                    <Grid container spacing={2}>
                        <Grid size={{ xs: 12, sm: 6 }}>
                            <FormControl fullWidth size="small">
                                <InputLabel>{t('filebrowser_main.fft_size', { defaultValue: 'FFT Size' })}</InputLabel>
                                <Select
                                    value={waterfallTaskOptions.fft_size}
                                    label={t('filebrowser_main.fft_size', { defaultValue: 'FFT Size' })}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange(
                                            'fft_size',
                                            Number(event.target.value)
                                        )
                                    }
                                >
                                    {WATERFALL_FFT_OPTIONS.map((size) => (
                                        <MenuItem key={size} value={size}>
                                            {size}
                                        </MenuItem>
                                    ))}
                                </Select>
                            </FormControl>
                        </Grid>
                        <Grid size={{ xs: 12, sm: 6 }}>
                            <FormControl fullWidth size="small">
                                <InputLabel>{t('filebrowser_main.window', { defaultValue: 'Window' })}</InputLabel>
                                <Select
                                    value={waterfallTaskOptions.window}
                                    label={t('filebrowser_main.window', { defaultValue: 'Window' })}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange('window', event.target.value)
                                    }
                                >
                                    {WATERFALL_WINDOW_OPTIONS.map((windowName) => (
                                        <MenuItem key={windowName} value={windowName}>
                                            {windowName}
                                        </MenuItem>
                                    ))}
                                </Select>
                            </FormControl>
                        </Grid>
                        <Grid size={{ xs: 12, sm: 6 }}>
                            <FormControl fullWidth size="small">
                                <InputLabel>{t('filebrowser_main.color_map', { defaultValue: 'Color Map' })}</InputLabel>
                                <Select
                                    value={waterfallTaskOptions.color_map}
                                    label={t('filebrowser_main.color_map', { defaultValue: 'Color Map' })}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange('color_map', event.target.value)
                                    }
                                >
                                    {WATERFALL_COLOR_MAP_OPTIONS.map((map) => (
                                        <MenuItem key={map.id} value={map.id}>
                                            {map.name}
                                        </MenuItem>
                                    ))}
                                </Select>
                            </FormControl>
                        </Grid>
                        <Grid size={{ xs: 12, sm: 6 }}>
                            <FormControl fullWidth size="small">
                                <InputLabel>{t('filebrowser_main.overlap', { defaultValue: 'Overlap' })}</InputLabel>
                                <Select
                                    value={waterfallTaskOptions.overlap}
                                    label={t('filebrowser_main.overlap', { defaultValue: 'Overlap' })}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange(
                                            'overlap',
                                            Number(event.target.value)
                                        )
                                    }
                                >
                                    {WATERFALL_OVERLAP_OPTIONS.map((option) => (
                                        <MenuItem key={option.label} value={option.value}>
                                            {option.label}
                                        </MenuItem>
                                    ))}
                                </Select>
                            </FormControl>
                        </Grid>
                        <Grid size={{ xs: 12, sm: 6 }}>
                            <TextField
                                label={t('filebrowser_main.max_height', { defaultValue: 'Max Height' })}
                                type="number"
                                size="small"
                                fullWidth
                                inputProps={{ min: 64, max: 12000, step: 1 }}
                                value={waterfallTaskOptions.max_height}
                                onChange={(event) =>
                                    handleWaterfallOptionChange('max_height', event.target.value)
                                }
                            />
                        </Grid>
                    </Grid>

                    <FormControlLabel
                        control={
                            <Switch
                                checked={waterfallTaskOptions.auto_scale_db_range}
                                onChange={(event) =>
                                    handleWaterfallOptionChange(
                                        'auto_scale_db_range',
                                        event.target.checked
                                    )
                                }
                            />
                        }
                        label={t('filebrowser_main.auto_scale_db_range', { defaultValue: 'Auto-scale dB range' })}
                    />

                    {!waterfallTaskOptions.auto_scale_db_range && (
                        <Grid container spacing={2}>
                            <Grid size={{ xs: 12, sm: 6 }}>
                                <TextField
                                    label={t('filebrowser_main.db_min', { defaultValue: 'dB Min' })}
                                    type="number"
                                    size="small"
                                    fullWidth
                                    value={waterfallTaskOptions.db_min}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange('db_min', event.target.value)
                                    }
                                />
                            </Grid>
                            <Grid size={{ xs: 12, sm: 6 }}>
                                <TextField
                                    label={t('filebrowser_main.db_max', { defaultValue: 'dB Max' })}
                                    type="number"
                                    size="small"
                                    fullWidth
                                    value={waterfallTaskOptions.db_max}
                                    onChange={(event) =>
                                        handleWaterfallOptionChange('db_max', event.target.value)
                                    }
                                />
                            </Grid>
                        </Grid>
                    )}

                </DialogContent>
                <DialogActions>
                    <CapsButton onClick={handleCloseWaterfallDialog}>{t('filebrowser_main.cancel', { defaultValue: 'Cancel' })}</CapsButton>
                    <CapsButton onClick={handleSubmitWaterfallDialog} variant="contained">
                        {t('filebrowser_main.start_generation', { defaultValue: 'Start Generation' })}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            {/* Recording Details Dialog */}
            {selectedItem?.type === 'recording' && (
                <RecordingDialog
                    open={detailsOpen}
                    onClose={handleCloseDetails}
                    recording={selectedItem}
                    socket={socket}
                />
            )}

            {/* Observation images and standalone decoded images share one viewer. */}
            {(selectedItem?.type === 'snapshot' || (selectedItem?.type === 'decoded' && selectedItem?.url?.endsWith('.png'))) && (
                <ImageViewerDialog
                    open={detailsOpen}
                    onClose={handleCloseDetails}
                    src={selectedItem.url}
                    title={selectedItem.displayName || selectedItem.name || selectedItem.filename}
                    metadata={selectedItem.metadata}
                    timezone={timezone}
                    locale={locale}
                    imageWidth={selectedItem.width}
                    imageHeight={selectedItem.height}
                    sizeLabel={formatBytes(selectedItem.size || 0)}
                    details={selectedItem.type === 'snapshot' ? [
                        { label: t('sort.captured_at', 'Date Captured'), value: getFileBrowserDate(selectedItem, 'captured_at') ? formatDate(getFileBrowserDate(selectedItem, 'captured_at')) : null },
                        { label: t('filebrowser_main.modified', { defaultValue: 'Modified' }), value: selectedItem.modified ? formatDate(selectedItem.modified) : null },
                    ] : []}
                    onDownload={() => handleDownload(selectedItem)}
                />
            )}

            {/* Download Confirmation Dialog */}
            <Dialog
                open={Boolean(itemToDownload)}
                onClose={() => setItemToDownload(null)}
                maxWidth="sm"
                fullWidth
                aria-labelledby="download-confirmation-title"
                aria-describedby="download-confirmation-description"
            >
                <DialogTitle id="download-confirmation-title">
                    {t('download_dialog.title', 'Confirm Download')}
                </DialogTitle>
                <DialogContent>
                    <Typography sx={{ fontFamily: 'monospace', overflowWrap: 'anywhere', mb: 1 }}>
                        {itemToDownload?.displayName || itemToDownload?.name || itemToDownload?.filename || itemToDownload?.foldername}
                    </Typography>
                    {Number.isFinite(downloadSize) && downloadSize >= 0 && (
                        <Typography variant="body2" sx={{ mb: 2 }}>
                            {t('file_table_view.size', 'Size')}: {formatBytes(downloadSize)}
                        </Typography>
                    )}
                    <Typography id="download-confirmation-description" color="text.secondary">
                        {t('download_dialog.message', 'Large downloads may take a while to prepare and transfer. Do you want to continue?')}
                    </Typography>
                </DialogContent>
                <DialogActions>
                    <CapsButton onClick={() => setItemToDownload(null)} autoFocus>
                        {t('download_dialog.cancel', 'Cancel')}
                    </CapsButton>
                    <CapsButton onClick={confirmDownload} variant="contained" startIcon={<DownloadIcon />}>
                        {t('actions.download', 'Download')}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            {/* Delete Confirmation Dialog */}
            <Dialog
                open={deleteDialogOpen}
                onClose={handleCloseDeleteDialog}
                maxWidth="sm"
                fullWidth
                sx={{ zIndex: (theme) => theme.zIndex.modal + 1 }}
                PaperProps={{
                    sx: {
                        bgcolor: 'background.paper',
                        borderRadius: 2,
                    }
                }}
            >
                <DialogTitle
                    sx={{
                        bgcolor: 'error.main',
                        color: 'error.contrastText',
                        fontSize: '1.125rem',
                        fontWeight: 600,
                        py: 2,
                        display: 'flex',
                        alignItems: 'center',
                        gap: 1.5,
                    }}
                >
                    <Box
                        component="span"
                        sx={{
                            width: 24,
                            height: 24,
                            borderRadius: '50%',
                            bgcolor: 'error.contrastText',
                            color: 'error.main',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontWeight: 'bold',
                            fontSize: '1rem',
                        }}
                    >
                        !
                    </Box>
                    {itemToDelete?.type === 'recording'
                        ? t('delete_dialog.title_recording', 'Delete Recording')
                        : itemToDelete?.type === 'decoded_folder'
                        ? itemToDelete?.folder_kind === 'observation'
                            ? 'Delete Observation Folder'
                            : itemToDelete?.folder_kind === 'radiosonde'
                            ? 'Delete Radiosonde Captures'
                            : itemToDelete?.folder_kind === 'aprs'
                            ? 'Delete APRS Station Captures'
                            : t('delete_dialog.title_decoded_folder', 'Delete Decoded Folder')
                        : itemToDelete?.type === 'decoded'
                        ? t('delete_dialog.title_decoded', 'Delete Decoded File')
                        : itemToDelete?.type === 'audio'
                        ? t('delete_dialog.title_audio', 'Delete Audio Recording')
                        : itemToDelete?.type === 'transcription'
                        ? t('delete_dialog.title_transcription', 'Delete Transcription')
                        : t('delete_dialog.title_snapshot', 'Delete Snapshot')}
                </DialogTitle>
                <DialogContent sx={{ px: 3, pt: 3, pb: 3 }}>
                    <Typography variant="body1" sx={{ mt: 2, mb: 2, color: 'text.primary' }}>
                        {t('delete_dialog.warning', 'This action cannot be undone!')}
                    </Typography>
                    <Typography variant="body2" sx={{ mb: 2, fontWeight: 600, color: 'text.secondary' }}>
                        {t('delete_dialog.confirm', 'Are you sure you want to delete')}:
                    </Typography>
                    <Box sx={{
                        p: 2,
                        bgcolor: (theme) => theme.palette.mode === 'dark' ? 'grey.900' : 'grey.50',
                        borderRadius: 1,
                        border: (theme) => `1px solid ${theme.palette.divider}`,
                    }}>
                        <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1, color: 'text.primary' }}>
                            {itemToDelete?.displayName || itemToDelete?.name}
                        </Typography>
                        <Box sx={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: 1, columnGap: 2 }}>
                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                {t('filebrowser_main.type', { defaultValue: 'Type:' })}
                            </Typography>
                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                {itemToDelete?.type === 'recording' ? 'Recording' :
                                 itemToDelete?.folder_kind === 'observation' ? 'Observation Folder' :
                                 itemToDelete?.type === 'decoded_folder' ? 'Decoded Folder' :
                                 itemToDelete?.type === 'decoded' ? 'Decoded File' :
                                 itemToDelete?.type === 'audio' ? 'Audio Recording' :
                                 itemToDelete?.type === 'transcription' ? 'Transcription' : 'Snapshot'}
                            </Typography>

                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                {t('filebrowser_main.size', { defaultValue: 'Size:' })}
                            </Typography>
                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                {formatBytes(itemToDelete?.data_size || itemToDelete?.size || 0)}
                            </Typography>

                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                {t('sort.captured_at', 'Date Captured')}
                            </Typography>
                            <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                {itemToDelete && formatDate(getFileBrowserDate(itemToDelete, 'captured_at'))}
                            </Typography>
                        </Box>
                        {itemToDelete?.type === 'recording' && (
                            <Typography variant="body2" sx={{ mt: 2, fontSize: '0.813rem', color: 'warning.main', fontStyle: 'italic' }}>
                                {t('recording.delete_message', 'This will delete the data file, metadata file, and snapshot.')}
                            </Typography>
                        )}
                        {itemToDelete?.folder_kind === 'observation' && (
                            <Typography variant="body2" sx={{ mt: 2, fontSize: '0.813rem', color: 'warning.main', fontStyle: 'italic' }}>
                                {t('filebrowser_main.this_will_delete_the_observation_and_every_recording_ima', { defaultValue: 'This will delete the observation and every recording, image, and artifact it contains.' })}
                            </Typography>
                        )}
                    </Box>
                </DialogContent>
                <DialogActions
                    sx={{
                        bgcolor: (theme) => theme.palette.mode === 'dark' ? 'grey.900' : 'grey.50',
                        borderTop: (theme) => `1px solid ${theme.palette.divider}`,
                        px: 3,
                        py: 2,
                        gap: 1.5,
                    }}
                >
                    <CapsButton
                        onClick={handleCloseDeleteDialog}
                        disabled={isDeleting}
                        variant="outlined"
                        color="inherit"
                        sx={{
                            minWidth: 100,

                            fontWeight: 500,
                        }}
                    >
                        {t('delete_dialog.cancel', 'Cancel')}
                    </CapsButton>
                    <CapsButton
                        onClick={confirmDelete}
                        loading={isDeleting}
                        color="error"
                        variant="contained"
                        sx={{
                            minWidth: 100,

                            fontWeight: 600,
                        }}
                    >
                        {t('delete_dialog.delete', 'Delete')}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            {/* Batch Delete Confirmation Dialog */}
            <Dialog
                open={batchDeleteDialogOpen}
                onClose={handleCloseBatchDeleteDialog}
                maxWidth="sm"
                fullWidth
                PaperProps={{
                    sx: {
                        bgcolor: 'background.paper',
                        borderRadius: 2,
                    }
                }}
            >
                <DialogTitle
                    sx={{
                        bgcolor: 'error.main',
                        color: 'error.contrastText',
                        fontSize: '1.125rem',
                        fontWeight: 600,
                        py: 2,
                        display: 'flex',
                        alignItems: 'center',
                        gap: 1.5,
                    }}
                >
                    <Box
                        component="span"
                        sx={{
                            width: 24,
                            height: 24,
                            borderRadius: '50%',
                            bgcolor: 'error.contrastText',
                            color: 'error.main',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontWeight: 'bold',
                            fontSize: '1rem',
                        }}
                    >
                        !
                    </Box>
                    {t('batch_delete_dialog.title', 'Delete Multiple Items')}
                </DialogTitle>
                <DialogContent sx={{ px: 3, pt: 3, pb: 3 }}>
                    <Typography variant="body1" sx={{ mt: 2, mb: 2, color: 'text.primary' }}>
                        {t('delete_dialog.warning', 'This action cannot be undone!')}
                    </Typography>
                    <Typography variant="body2" sx={{ mb: 2, fontWeight: 600, color: 'text.secondary' }}>
                        {t('batch_delete_dialog.confirm', 'Are you sure you want to delete {{count}} item(s)?', { count: selectedItems.length })}
                    </Typography>
                    <Box sx={{
                        maxHeight: 300,
                        overflowY: 'auto',
                        bgcolor: (theme) => theme.palette.mode === 'dark' ? 'grey.900' : 'grey.50',
                        borderRadius: 1,
                        border: (theme) => `1px solid ${theme.palette.divider}`,
                    }}>
                        {selectedItems.map((key, index) => {
                            const item = files.find(f => {
                                const itemKey = f.type === 'recording' ? f.name : f.filename;
                                return itemKey === key;
                            });
                            if (!item) return null;
                            return (
                                <Box
                                    key={key}
                                    sx={{
                                        p: 2,
                                        borderBottom: index < selectedItems.length - 1 ? (theme) => `1px solid ${theme.palette.divider}` : 'none',
                                    }}
                                >
                                    <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1, color: 'text.primary' }}>
                                        {item.displayName || item.name || item.filename}
                                    </Typography>
                                    <Box sx={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: 1, columnGap: 2 }}>
                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                            {t('filebrowser_main.type', { defaultValue: 'Type:' })}
                                        </Typography>
                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                            {item.type === 'recording' ? 'Recording' :
                                             item.type === 'decoded_folder' ? 'Decoded Folder' :
                                             item.type === 'decoded' ? 'Decoded File' :
                                             item.type === 'audio' ? 'Audio Recording' :
                                             item.type === 'transcription' ? 'Transcription' : 'Snapshot'}
                                        </Typography>

                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                            {t('filebrowser_main.size', { defaultValue: 'Size:' })}
                                        </Typography>
                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                            {formatBytes(item.data_size || item.size || 0)}
                                        </Typography>

                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.secondary', fontWeight: 500 }}>
                                            {t('sort.captured_at', 'Date Captured')}
                                        </Typography>
                                        <Typography variant="body2" sx={{ fontSize: '0.813rem', color: 'text.primary' }}>
                                            {formatDate(getFileBrowserDate(item, 'captured_at'))}
                                        </Typography>
                                    </Box>
                                </Box>
                            );
                        })}
                    </Box>
                    <Typography variant="body2" sx={{ mt: 2, fontSize: '0.813rem', color: 'warning.main', fontStyle: 'italic' }}>
                        {t('batch_delete_dialog.message', 'This will permanently delete all selected recordings and snapshots.')}
                    </Typography>
                </DialogContent>
                <DialogActions
                    sx={{
                        bgcolor: (theme) => theme.palette.mode === 'dark' ? 'grey.900' : 'grey.50',
                        borderTop: (theme) => `1px solid ${theme.palette.divider}`,
                        px: 3,
                        py: 2,
                        gap: 1.5,
                    }}
                >
                    <CapsButton
                        onClick={handleCloseBatchDeleteDialog}
                        disabled={isDeleting}
                        variant="outlined"
                        color="inherit"
                        sx={{
                            minWidth: 100,

                            fontWeight: 500,
                        }}
                    >
                        {t('delete_dialog.cancel', 'Cancel')}
                    </CapsButton>
                    <CapsButton
                        onClick={confirmBatchDelete}
                        loading={isDeleting}
                        color="error"
                        variant="contained"
                        sx={{
                            minWidth: 100,

                            fontWeight: 600,
                        }}
                    >
                        {t('delete_dialog.delete', 'Delete')}
                    </CapsButton>
                </DialogActions>
            </Dialog>

            {/* Telemetry Viewer Dialog */}
            <TelemetryViewerDialog
                open={telemetryViewerOpen}
                onClose={() => closeViewer(() => setTelemetryViewerOpen(false))}
                file={telemetryFile}
                metadata={telemetryMetadata}
                socket={socket}
                onMetadataChange={(metadata) => {
                    setTelemetryMetadata(metadata);
                    // An explicit reparse can change which observation files
                    // contain decoded values, so refresh their cached badges.
                    setTelemetryRevision((revision) => revision + 1);
                }}
            />

            {/* Audio Dialog */}
            <AudioDialog
                open={audioDialogOpen}
                onClose={() => closeViewer(() => setAudioDialogOpen(false))}
                audio={audioFile}
                metadata={audioMetadata}
            />

            {/* Transcription Dialog */}
            <TranscriptionDialog
                open={transcriptionDialogOpen}
                onClose={() => closeViewer(() => setTranscriptionDialogOpen(false))}
                transcription={transcriptionFile}
            />

            {/* METEOR M2-X LRPT Folder Dialog */}
            <MeteorM2xLrptFolderDialog
                open={meteorM2xLrptFolderDialogOpen}
                onClose={() => handleCloseMeteorProduct(setMeteorM2xLrptFolderDialogOpen)}
                folder={meteorM2xLrptFolder}
            />

            {/* METEOR HRPT Folder Dialog */}
            <MeteorHrptFolderDialog
                open={meteorHrptFolderDialogOpen}
                onClose={() => handleCloseMeteorProduct(setMeteorHrptFolderDialogOpen)}
                folder={meteorHrptFolder}
            />

            <ObservationFolderDialog
                open={observationFolderDialogOpen}
                onClose={() => closeViewer(() => setObservationFolderDialogOpen(false))}
                folder={observationFolder}
                socket={socket}
                telemetryRevision={telemetryRevision}
                runningWaterfallPaths={runningWaterfallPaths}
                onOpenArtifact={handleObservationArtifact}
                onGenerateWaterfall={handleOpenWaterfallDialog}
                onProcessRecording={handleOpenProcessing}
                onDelete={handleDeleteObservation}
            />

            {aircraftFolder && <AircraftFolderDialog folder={aircraftFolder} socket={socket}
                onClose={() => closeViewer(() => setAircraftFolder(null))} onDelete={handleDelete} />}
            {meshtasticFolder && <MeshtasticFolderDialog key={meshtasticFolder.id} folder={meshtasticFolder} socket={socket}
                onClose={() => closeViewer(() => setMeshtasticFolder(null))} onOpenPacket={handleViewTelemetry} onDelete={handleDelete} />}
            {aprsFolder && <AprsFolderDialog key={aprsFolder.id} folder={aprsFolder} socket={socket}
                onClose={() => closeViewer(() => setAprsFolder(null))} onOpenPacket={handleViewTelemetry} onDelete={handleDelete} />}
            {radiosondeFolder && <RadiosondeFolderDialog
                key={radiosondeFolder.id}
                folder={radiosondeFolder}
                socket={socket}
                onClose={() => closeViewer(() => setRadiosondeFolder(null))}
                onOpenPacket={handleViewTelemetry}
                onDelete={handleDelete}
            />}

            {/* Processing Dialog */}
            <ProcessingDialog
                open={processingDialogOpen}
                onClose={() => setProcessingDialogOpen(false)}
                recording={processingRecording}
            />

            {routeLoad?.key === fileRouteKey && <DialogLoadState error={routeLoad.error} onClose={navigation.close} />}

            {/* Date-based storage purge */}
            <PurgeDialog
                open={purgeDialogOpen}
                onClose={() => setPurgeDialogOpen(false)}
                socket={socket}
            />
        </Box>
    );
}
