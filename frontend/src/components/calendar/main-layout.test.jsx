import {configureStore} from '@reduxjs/toolkit';
import {Provider} from 'react-redux';
import {ThemeProvider} from '@mui/material/styles';
import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import '../../i18n/config.js';
import {setupTheme} from '../../theme.js';
import {dayKey} from './dates.js';
import CalendarPage from './main-layout.jsx';
import schedulerReducer from '../scheduler/scheduler-slice.jsx';
import {createMemoryRouter, Outlet, RouterProvider} from 'react-router';
import {DialogNavigationProvider} from '../common/dialog-navigation.jsx';
import {withDialogRoutes} from '../common/dialog-routes.js';
import SchedulerDialogHost from '../scheduler/scheduler-dialog-host.jsx';
import RouteDialogHost from '../common/route-dialog-host.jsx';

const {socket, handlers} = vi.hoisted(() => {
    const handlers = new Map();
    const socket = {timeout: vi.fn(), emitWithAck: vi.fn(), emit: vi.fn(),
        on: vi.fn((name, callback) => handlers.set(name, callback)),
        off: vi.fn((name, callback) => {if (handlers.get(name) === callback) handlers.delete(name);}),
    };
    return {socket, handlers};
});
vi.mock('../common/socket.jsx', () => ({useSocket: () => ({socket})}));

function observation(id, satellite, start, end) {
    return {id: `observations:${id}`, source_id: id, source: 'observations', kind: 'observation',
        title: `${satellite} pass ${id}`, satellites: [{name: satellite, norad_id: 25544}],
        start, end, status: 'scheduled', enabled: true,
        frequencies: [{hz: 145800000, mode: 'FM'}],
        observation: {monitored_satellite_id: 'monitor-1', pass_start: new Date(Date.parse(start) - 120000).toISOString(),
            pass_end: new Date(Date.parse(end) + 60000).toISOString(), peak_altitude: 72.5}};
}
const fixtures = [
    observation('earlier', 'ISS', '2026-11-17T09:00:00Z', '2026-11-17T09:10:00Z'),
    ...Array.from({length: 4}, (_, index) => observation(String(index), index === 1 ? 'AO-91' : 'ISS',
        `2026-11-18T${10 + index}:00:00Z`, `2026-11-18T${10 + index}:10:00Z`)),
];
const mixedEvents = [
    fixtures[1],
    {id: 'gscontrol:sstv', source: 'gscontrol', source_id: 'sstv', feed_id: 'announcements', kind: 'sstv',
        title: 'ISS SSTV activity', satellites: [{name: 'ISS'}], start: '2026-11-18', end: '2026-11-19', time_precision: 'date'},
    {id: 'gscontrol:launch', source: 'gscontrol', source_id: 'launch', feed_id: 'launches', kind: 'launch',
        title: 'Satellite launch', start: '2026-11-18', end: '2026-11-19', time_precision: 'date'},
];
const reply = events => ({success: true, data: {events, sources: [{id: 'observations'}]}});

beforeEach(() => {
    localStorage.clear();
    vi.spyOn(Date, 'now').mockReturnValue(new Date('2026-11-18T12:00:00Z').getTime());
    handlers.clear();
    socket.emit.mockReset();
    socket.timeout.mockReset().mockReturnValue(socket);
    socket.emitWithAck.mockReset().mockImplementation((_event, {data}) => Promise.resolve(reply(
        fixtures.filter(event => dayKey(event.start, data.timezone) < data.end && dayKey(event.end, data.timezone) >= data.start),
    )));
});
afterEach(() => vi.restoreAllMocks());

async function renderCalendar(userId = 'admin-1', route = null) {
    const store = configureStore({reducer: {
        auth: () => ({user: {id: userId, role: 'admin'}}),
        scheduler: schedulerReducer,
        preferences: () => ({preferences: [{name: 'timezone', value: 'Asia/Tokyo'}, {name: 'locale', value: 'en-GB'}]}),
    }});
    const router = route ? createMemoryRouter(withDialogRoutes([{
        Component: () => <DialogNavigationProvider><Outlet /><SchedulerDialogHost /><RouteDialogHost /></DialogNavigationProvider>,
        children: [{path: 'calendar', lazy: async () => ({Component: CalendarPage})}],
    }]), {initialEntries: [route]}) : null;
    const result = render(<Provider store={store}><ThemeProvider theme={setupTheme('dark')}>
        {router ? <RouterProvider router={router} /> : <CalendarPage />}
    </ThemeProvider></Provider>);
    if (router) await screen.findByLabelText('Satellite events calendar');
    await waitFor(() => expect(screen.getByLabelText('Satellite events calendar')).toHaveAttribute('aria-busy', 'false'));
    return {...result, store, router};
}

it('keeps the calendar filters and selected period through event Back and Forward', async () => {
    const {router} = await renderCalendar('admin-1', '/calendar');
    fireEvent.change(screen.getByRole('textbox', {name: 'Search events'}), {target: {value: 'ISS'}});
    fireEvent.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    await screen.findByRole('dialog');
    expect(router.state.location.pathname).toBe('/calendar/events/observations%3Aearlier');
    expect(new URLSearchParams(router.state.location.search).get('date')).toBe('2026-11-17');
    await act(() => router.navigate(-1));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByRole('textbox', {name: 'Search events'})).toHaveValue('ISS');
    await act(() => router.navigate(1));
    await screen.findByRole('dialog');
    expect(screen.getByRole('heading', {name: 'ISS'})).toBeInTheDocument();
});

it('uses a pasted event date to load events outside the current month', async () => {
    const event = observation('summer', 'SummerSat', '2026-07-14T09:00:00Z', '2026-07-14T09:10:00Z');
    socket.emitWithAck.mockResolvedValue(reply([event]));
    const {router} = await renderCalendar('admin-1', '/calendar/events/observations%3Asummer?date=2026-07-14');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', {name: 'SummerSat'})).toBeInTheDocument();
    expect(screen.getByText('July 2026')).toBeInTheDocument();
    expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {
        cmd: 'get-calendar-events', data: {start: '2026-06-29', end: '2026-08-10', timezone: 'Asia/Tokyo'},
    });
    fireEvent.click(within(dialog).getAllByRole('button', {name: 'Close', exact: true}).at(-1));
    await waitFor(() => expect(router.state.location.pathname).toBe('/calendar'));
});

it('unwinds a calendar event, results and product preview one level at a time with Back', async () => {
    const fullObservation = {id: 'earlier', name: 'ISS pass earlier', satellite: {name: 'ISS'},
        status: 'completed', execution_log: [{timestamp: '2026-11-17T09:10:00Z', level: 'info', event: 'Recording complete'}]};
    socket.emitWithAck.mockImplementation((_event, {cmd}) => Promise.resolve(cmd === 'get-scheduled-observations'
        ? {success: true, data: fullObservation} : reply(fixtures)));
    socket.emit.mockImplementation((_event, {cmd}, callback) => callback?.({success: true,
        data: cmd === 'filebrowser.query' ? {items: [{id: 'snapshot:pass.png', type: 'snapshot',
            name: 'Pass waterfall.png', url: '/snapshots/pass.png', size: 2048}]} : fullObservation}));
    const {router} = await renderCalendar('admin-1', '/calendar');
    fireEvent.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    fireEvent.click(await screen.findByRole('button', {name: 'View results'}));
    await waitFor(() => expect(router.state.location.pathname).toBe('/calendar/events/observations%3Aearlier/observations/earlier/results'));
    await screen.findByText('Recording complete', {}, {timeout: 5000});
    fireEvent.click(screen.getByRole('tab', {name: 'Downloaded Data'}));
    fireEvent.click(await screen.findByRole('button', {name: /Pass waterfall.png/}));
    await screen.findByRole('img', {name: 'Pass waterfall.png'});
    expect(new URLSearchParams(router.state.location.search).get('file')).toBe('snapshot:pass.png');
    await act(() => router.navigate(-1));
    await waitFor(() => expect(screen.queryByRole('img', {name: 'Pass waterfall.png'})).not.toBeInTheDocument());
    expect(screen.getByRole('tab', {name: 'Downloaded Data'})).toHaveAttribute('aria-selected', 'true');
    await act(() => router.navigate(-1));
    await screen.findByRole('dialog', {name: 'ISS'});
    expect(router.state.location.pathname).toBe('/calendar/events/observations%3Aearlier');
    await act(() => router.navigate(1));
    await screen.findByText('Recording complete');
    await act(() => router.navigate(1));
    await screen.findByRole('img', {name: 'Pass waterfall.png'});
});

it('gives feed settings their own history entry and restores them with Forward', async () => {
    const {router} = await renderCalendar('admin-1', '/calendar');
    fireEvent.click(screen.getByRole('button', {name: 'Calendar feeds'}));
    await screen.findByRole('dialog', {name: 'Calendar feeds'});
    expect(new URLSearchParams(router.state.location.search).get('panel')).toBe('feeds');
    fireEvent.click(screen.getByRole('button', {name: 'About this service'}));
    await screen.findByRole('dialog', {name: 'External calendar feeds'});
    await act(() => router.navigate(-1));
    await screen.findByRole('dialog', {name: 'Calendar feeds'});
    await act(() => router.navigate(-1));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(router.state.location.pathname).toBe('/calendar');
    await act(() => router.navigate(1));
    await screen.findByRole('dialog', {name: 'Calendar feeds'});
    expect(socket.emitWithAck.mock.calls.every(([, request]) => request.cmd === 'get-calendar-events')).toBe(true);
});

it('uses the timezone preference to request the visible range, navigate periods and views, and return to today', async () => {
    const user = userEvent.setup();
    await renderCalendar();
    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'get-calendar-events', data: {start: '2026-10-26', end: '2026-12-07', timezone: 'Asia/Tokyo'},
    });
    expect(screen.queryByRole('combobox', {name: 'Timezone'})).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', {name: 'November 2026'})).toBeVisible();
    await user.click(screen.getByRole('button', {name: 'Next period'}));
    expect(screen.getByRole('heading', {name: 'December 2026'})).toBeVisible();
    await user.click(screen.getByRole('button', {name: 'Today'}));
    expect(screen.getByRole('heading', {name: 'November 2026'})).toBeVisible();
    await user.click(screen.getByRole('button', {name: 'Week', exact: true}));
    expect(screen.getByRole('heading', {name: /16 Nov.*22 Nov 2026/})).toBeVisible();
    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'get-calendar-events', data: {start: '2026-11-16', end: '2026-11-23', timezone: 'Asia/Tokyo'},
    });
    await user.click(screen.getByRole('button', {name: 'Agenda', exact: true}));
    expect(screen.getByRole('heading', {name: 'November 2026'})).toBeVisible();
    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'get-calendar-events', data: {start: '2026-11-01', end: '2026-12-01', timezone: 'Asia/Tokyo'},
    });
});

it('omits uncertain launches from month, week and agenda views', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue(reply([
        {id: 'gscontrol:uncertain', source: 'gscontrol', source_id: 'uncertain', kind: 'launch', feed_id: 'launches', title: 'Uncertain launch', start: '2026-01-01', end: '2027-01-01', time_precision: 'date'},
        {id: 'gscontrol:dated', source: 'gscontrol', source_id: 'dated', kind: 'launch', feed_id: 'launches', title: 'Known launch day', start: '2026-11-18', end: '2026-11-19', time_precision: 'date'},
    ]));
    await renderCalendar();
    for (const view of ['Month', 'Week', 'Agenda']) {
        await user.click(screen.getByRole('button', {name: view, exact: true}));
        expect(screen.queryByRole('button', {name: /Uncertain launch/})).not.toBeInTheDocument();
        const card = await screen.findByRole('button', {name: /Known launch day/});
        expect(card).toBeVisible();
        expect(within(card).getAllByText('Launches', {exact: true})).toHaveLength(1);
    }
    await user.click(screen.getByRole('button', {name: /Known launch day/}));
    expect(within(screen.getByRole('dialog')).getAllByText('Launches', {exact: true})).toHaveLength(1);
});

it('combines search and activity filters and recovers from an empty result', async () => {
    const user = userEvent.setup();
    await renderCalendar();
    await user.click(screen.getByRole('button', {name: 'Agenda', exact: true}));
    await user.type(screen.getByRole('textbox', {name: 'Search events'}), 'ISS');
    const calendar = screen.getByRole('region');
    expect(within(calendar).queryByRole('button', {name: /AO-91/})).not.toBeInTheDocument();
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    await user.click(screen.getByRole('option', {name: 'All activities'}));
    await user.click(screen.getByRole('option', {name: 'Telemetry'}));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    expect(within(calendar).getByText('No events in this view')).toBeVisible();
    await user.clear(screen.getByRole('textbox', {name: 'Search events'}));
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    await user.click(screen.getByRole('option', {name: 'All activities'}));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    expect(within(calendar).getByRole('button', {name: /AO-91/})).toBeVisible();
});

it('checks and unchecks activities independently, retaining choices across views and refresh', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue(reply(mixedEvents));
    await renderCalendar();
    await user.click(screen.getByRole('button', {name: 'Agenda', exact: true}));
    const cards = mixedEvents.map(event => screen.getByRole('button', {name: new RegExp(event.title)}));
    // The cards themselves must use the activity palette, not just their pills.
    expect(new Set(cards.map(card => getComputedStyle(card).borderLeftColor)).size).toBe(3);
    const requestsBeforeFiltering = socket.emitWithAck.mock.calls.length;
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    expect(screen.getByRole('listbox')).toHaveAttribute('aria-multiselectable', 'true');
    expect(screen.getByRole('option', {name: 'All activities'})).toHaveAttribute('aria-selected', 'true');
    await user.click(screen.getByRole('option', {name: 'Launches'}));
    expect(screen.getByRole('option', {name: 'Launches'})).toHaveAttribute('aria-selected', 'false');
    await user.click(screen.getByRole('option', {name: 'SSTV', exact: true}));
    expect(screen.getByRole('option', {name: 'SSTV', exact: true})).toHaveAttribute('aria-selected', 'false');
    await user.click(screen.getByRole('option', {name: 'SSTV', exact: true}));
    expect(screen.getByRole('option', {name: 'SSTV', exact: true})).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    expect(screen.getByRole('button', {name: /ISS pass 0/})).toBeVisible();
    expect(screen.getByRole('button', {name: /ISS SSTV activity/})).toBeVisible();
    expect(screen.queryByRole('button', {name: /Satellite launch/})).not.toBeInTheDocument();
    expect(socket.emitWithAck.mock.calls).toHaveLength(requestsBeforeFiltering);
    await user.click(screen.getByRole('button', {name: 'Week', exact: true}));
    await user.click(screen.getByRole('button', {name: 'Refresh', exact: true}));
    await waitFor(() => expect(screen.getByRole('region')).toHaveAttribute('aria-busy', 'false'));
    expect(screen.queryByRole('button', {name: /Satellite launch/})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: /ISS SSTV activity/})).toBeVisible();
});

it('can hide every activity and restore the checklist using All activities', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue(reply(mixedEvents));
    await renderCalendar();
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    await user.click(screen.getByRole('option', {name: 'All activities'}));
    expect(screen.getAllByRole('option').every(option => option.getAttribute('aria-selected') === 'false')).toBe(true);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    expect(screen.getByRole('combobox', {name: 'Activity'})).toHaveTextContent('No activities');
    expect(screen.getByText('No events in this view')).toBeVisible();
    expect(screen.getByText('Events in this period: 0')).toBeVisible();
    expect(screen.queryByRole('button', {name: 'Open calendar feeds'})).not.toBeInTheDocument();
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    await user.click(screen.getByRole('option', {name: 'All activities'}));
    expect(screen.getAllByRole('option').every(option => option.getAttribute('aria-selected') === 'true')).toBe(true);
    await user.click(screen.getByRole('option', {name: 'Launches'}));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    await user.click(screen.getByRole('combobox', {name: 'Activity'}));
    await user.click(screen.getByRole('option', {name: 'All activities'}));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
    expect(screen.getByRole('combobox', {name: 'Activity'})).toHaveTextContent('All activities');
    expect(screen.getByRole('button', {name: /Satellite launch/})).toBeVisible();
});

it('refreshes announcements and observations while preserving the visible period and filters', async () => {
    const user = userEvent.setup();
    await renderCalendar();
    await user.click(screen.getByRole('button', {name: 'Agenda', exact: true}));
    await user.type(screen.getByRole('textbox', {name: 'Search events'}), 'ISS');
    let finish;
    socket.emitWithAck.mockReturnValueOnce(new Promise(resolve => {finish = resolve;}));
    const refresh = screen.getByRole('button', {name: 'Refresh', exact: true});
    await user.click(refresh);
    expect(refresh).toBeDisabled();
    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'refresh-calendar-events', data: {start: '2026-11-01', end: '2026-12-01', timezone: 'Asia/Tokyo'},
    });
    const updated = observation('new', 'ISS', '2026-11-18T15:00:00Z', '2026-11-18T15:10:00Z');
    const announcement = {id: 'gscontrol:new', source: 'gscontrol', source_id: 'new', kind: 'sstv',
        title: 'Fresh ISS announcement', start: '2026-11-18', end: '2026-11-19',
        time_precision: 'date', satellites: [{name: 'ISS'}]};
    await act(async () => finish(reply([updated, announcement])));
    expect(refresh).toBeEnabled();
    expect(screen.getByRole('button', {name: /ISS pass new/})).toBeVisible();
    expect(screen.getByRole('button', {name: /Fresh ISS announcement/})).toBeVisible();
    expect(screen.queryByRole('button', {name: /ISS pass earlier/})).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', {name: 'Search events'})).toHaveValue('ISS');
    expect(screen.getByRole('button', {name: 'Agenda', exact: true})).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('heading', {name: 'November 2026'})).toBeVisible();
});

it('shares the local feed selection across users and keeps refresh available', async () => {
    const user = userEvent.setup();
    let enabled = true;
    const status = () => ({id: 'gscontrol', enabled: false, consented: false, feeds: [{id: 'observations', enabled}]});
    socket.emitWithAck.mockImplementation((_event, {cmd, data}) => {
        if (cmd === 'calendar.external.update') {
            enabled = data.enabled;
            return Promise.resolve({success: true, data: status()});
        }
        return Promise.resolve({success: true, data: {events: enabled ? [fixtures[0]] : [], sources: [status()]}});
    });
    const {unmount} = await renderCalendar();
    await user.click(screen.getByRole('button', {name: 'Calendar feeds'}));
    await user.click(screen.getByRole('switch', {name: 'Local observations'}));
    await waitFor(() => expect(screen.getByRole('switch', {name: 'Local observations'})).not.toBeChecked());
    let close = within(screen.getByRole('dialog', {name: 'Calendar feeds'})).getAllByRole('button', {name: 'Close'}).at(-1);
    // Saving disables Close; clicking it early is ignored and leaves the calendar hidden.
    await waitFor(() => expect(close).toBeEnabled());
    await user.click(close);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.queryByRole('button', {name: /ISS pass earlier/})).not.toBeInTheDocument();
    expect(localStorage.getItem('calendar.observations.admin-1')).toBeNull();
    await user.click(screen.getByRole('button', {name: 'Refresh', exact: true}));
    await waitFor(() => expect(screen.getByRole('region')).toHaveAttribute('aria-busy', 'false'));
    unmount();
    await renderCalendar('admin-2');
    expect(screen.queryByRole('button', {name: /ISS pass earlier/})).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', {name: 'Calendar feeds'}));
    expect(screen.getByRole('switch', {name: 'Local observations'})).not.toBeChecked();
    await user.click(screen.getByRole('switch', {name: 'Local observations'}));
    await waitFor(() => expect(screen.getByRole('switch', {name: 'Local observations'})).toBeChecked());
    close = within(screen.getByRole('dialog', {name: 'Calendar feeds'})).getAllByRole('button', {name: 'Close'}).at(-1);
    await waitFor(() => expect(close).toBeEnabled());
    await user.click(close);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByRole('button', {name: /ISS pass earlier/})).toBeVisible());
});

it('expands crowded days and shows task, pass, frequency, and status details without origin', async () => {
    const user = userEvent.setup();
    await renderCalendar();
    const today = screen.getByLabelText('Wednesday, 18 November 2026', {selector: 'div'});
    await user.click(within(today).getByRole('button', {name: /more/}));
    expect(screen.getByRole('button', {name: 'Week', exact: true})).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Asia/Tokyo')).toBeVisible();
    expect(within(dialog).getByText('145.8 MHz · FM')).toBeVisible();
    expect(within(dialog).getByText('Tue, 17 Nov 2026, 18:00')).toBeVisible();
    expect(within(dialog).getByText('Tue, 17 Nov 2026, 17:58')).toBeVisible();
    expect(within(dialog).getByText('Local observation')).toBeVisible();
    expect(within(dialog).getByRole('region', {name: 'Scheduled task'})).toBeVisible();
    expect(within(dialog).getByRole('region', {name: 'Satellite pass'})).toBeVisible();
    expect(within(dialog).getByText('Duration: 10 mins')).toBeVisible();
    expect(within(dialog).queryByRole('region', {name: 'Origin'})).not.toBeInTheDocument();
    expect(within(dialog).queryByText('Generated from a monitored satellite')).not.toBeInTheDocument();
    expect(within(dialog).getByText('Scheduled')).toBeVisible();
    expect(within(dialog).getByText('72.5°')).toBeVisible();
    expect(within(dialog).queryByText(/fictional|sample/i)).not.toBeInTheDocument();
    socket.emitWithAck.mockResolvedValue(reply(fixtures.map(event => event.source_id === 'earlier' ? {...event, status: 'running'} : event)));
    act(() => handlers.get('observation-status-update')({id: 'earlier', status: 'running'}));
    await waitFor(() => expect(within(dialog).getByText('Running')).toBeVisible());
    socket.emitWithAck.mockResolvedValue(reply(fixtures.filter(event => event.source_id !== 'earlier')));
    act(() => handlers.get('scheduled-observations-changed')());
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
});

it('shows an honest empty state when the backend has no observations for the selected dates', async () => {
    const user = userEvent.setup();
    await renderCalendar();
    fireEvent.change(screen.getByLabelText('Go to date'), {target: {value: '2028-02-29'}});
    await user.click(screen.getByRole('button', {name: 'Agenda', exact: true}));
    await waitFor(() => expect(screen.getByText('No events in this view')).toBeVisible());
    expect(screen.getByText('Events in this period: 0')).toBeVisible();
    expect(screen.queryByRole('button', {name: 'Open calendar feeds'})).not.toBeInTheDocument();
});

it('opens the same feed settings from the empty overlay and removes the setup prompt after selecting a feed', async () => {
    const user = userEvent.setup();
    let observationsEnabled = false;
    const status = () => ({id: 'gscontrol', enabled: false, consented: false, feeds: [
        {id: 'observations', enabled: observationsEnabled},
        ...['announcements', 'space_weather', 'launches'].map(id => ({id, enabled: false})),
    ]});
    socket.emitWithAck.mockImplementation((_event, {cmd, data}) => {
        if (cmd === 'calendar.external.update') {
            observationsEnabled = data.enabled;
            return Promise.resolve({success: true, data: status()});
        }
        return Promise.resolve({success: true, data: {events: observationsEnabled ? [fixtures[0]] : [], sources: [status()]}});
    });
    await renderCalendar();
    for (const view of ['Month', 'Week', 'Agenda']) {
        await user.click(screen.getByRole('button', {name: view, exact: true}));
        expect(await screen.findByRole('button', {name: 'Open calendar feeds'})).toBeVisible();
    }
    expect(screen.getByText('Enable a feed to show its events here.')).toBeVisible();
    expect(screen.queryByText('Try another date or adjust the filters.')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', {name: 'Open calendar feeds'}));
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    const dialog = screen.getByRole('dialog', {name: 'Calendar feeds'});
    within(dialog).getAllByRole('switch').forEach(control => expect(control).not.toBeChecked());
    await user.click(within(dialog).getByRole('switch', {name: 'Local observations'}));
    await user.click(within(dialog).getAllByRole('button', {name: 'Close'}).at(-1));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.queryByRole('button', {name: 'Open calendar feeds'})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: /ISS pass earlier/})).toBeVisible();
    await user.click(screen.getByRole('button', {name: 'Calendar feeds'}));
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    expect(screen.getByRole('switch', {name: 'Local observations'})).toBeChecked();
});

it.each(['observations', 'announcements', 'space_weather', 'launches'])(
    'does not offer feed setup for an empty calendar when %s is selected', async selected => {
        socket.emitWithAck.mockResolvedValue({success: true, data: {events: [], sources: [{
            id: 'gscontrol', enabled: selected !== 'observations', feeds:
                ['observations', 'announcements', 'space_weather', 'launches'].map(id => ({id, enabled: id === selected})),
        }]}});
        await renderCalendar();
        expect(screen.getByText('No events in this view')).toBeVisible();
        expect(screen.getByText('Try another date or adjust the filters.')).toBeVisible();
        expect(screen.queryByRole('button', {name: 'Open calendar feeds'})).not.toBeInTheDocument();
    },
);

it('shows cached announcements with source links and preserves date precision in the preferred timezone', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue({success: true, data: {
        events: [{id: 'gscontrol:dated', source: 'gscontrol', source_id: 'dated', kind: 'ssdv',
            title: 'Reviewed SSDV announcement', start: '2026-11-18', end: '2026-11-20',
            time_precision: 'date', satellites: [{name: 'ISS'}], source_url: 'https://example.org/activity'}],
        sources: [{id: 'gscontrol', enabled: true, terms_version: 'events-1'}],
    }});
    await renderCalendar();
    expect(screen.queryByRole('switch', {name: 'Satellite announcements'})).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', {name: 'Calendar feeds'}));
    const feeds = screen.getByRole('dialog', {name: 'Calendar feeds'});
    expect(within(feeds).getByRole('switch', {name: 'Satellite announcements'})).toBeChecked();
    await user.click(within(feeds).getAllByRole('button', {name: 'Close'}).at(-1));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const day = screen.getByLabelText('Wednesday, 18 November 2026', {selector: 'div'});
    await user.click(within(day).getByRole('button', {name: /Reviewed SSDV announcement/}));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('18 Nov 2026')).toBeVisible();
    expect(within(dialog).getByText('19 Nov 2026')).toBeVisible();
    expect(within(dialog).getByText('Time or timezone unspecified')).toBeVisible();
    expect(within(dialog).queryByText('GS Control')).not.toBeInTheDocument();
    expect(within(dialog).getByRole('link', {name: 'example.org'})).toHaveAttribute('href', 'https://example.org/activity');
    expect(within(dialog).getByRole('link', {name: 'Open original source'})).toHaveAttribute('href', 'https://example.org/activity');
    expect(within(dialog).queryByRole('button', {name: 'Open observation'})).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', {name: 'View results'})).not.toBeInTheDocument();
    expect(within(dialog).queryByText(/Duration:/)).not.toBeInTheDocument();
    expect(socket.emitWithAck.mock.calls.every(([, request]) => request.cmd === 'get-calendar-events')).toBe(true);
});

it('distinguishes request failures from an empty calendar and supports retry', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockRejectedValueOnce(new Error('timeout'));
    await renderCalendar();
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load calendar events');
    expect(screen.queryByText('No events in this view')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', {name: 'Retry'}));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(screen.getAllByRole('button', {name: /ISS pass/}).length).toBeGreaterThan(0);
});

it('opens the existing observation editor with a freshly loaded complete record', async () => {
    const user = userEvent.setup();
    const {store} = await renderCalendar();
    await user.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    const fullObservation = {id: 'earlier', name: 'ISS pass earlier', satellite: {name: 'ISS'},
        sessions: [{sdr: {id: 'receiver-1'}, tasks: [{type: 'iq_recording'}]}]};
    socket.emitWithAck.mockResolvedValueOnce({success: true, data: fullObservation});

    await user.click(screen.getByRole('button', {name: 'Open observation'}));

    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'get-scheduled-observations', data: {observation_id: 'earlier'},
    });
    await waitFor(() => expect(store.getState().scheduler.dialogOpen).toBe(true));
    expect(store.getState().scheduler.selectedObservation).toEqual(fullObservation);
    expect(screen.getByRole('dialog', {name: 'ISS'})).toBeVisible();
});

it('opens the scheduler results dialog with the selected observation timeline and products', async () => {
    const user = userEvent.setup();
    const {store} = await renderCalendar();
    await user.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    const fullObservation = {id: 'earlier', name: 'ISS pass earlier', satellite: {name: 'ISS'},
        status: 'completed', execution_log: [{timestamp: '2026-11-17T09:10:00Z', level: 'info', event: 'IQ recording complete'}]};
    socket.emitWithAck.mockResolvedValueOnce({success: true, data: fullObservation});
    socket.emit.mockImplementation((_event, {cmd}, callback) => callback({success: true,
        data: cmd === 'filebrowser.query' ? {items: [{type: 'snapshot', name: 'ISS waterfall.png',
            url: '/files/ISS-waterfall.png', size: 2048}]} : fullObservation}));

    await user.click(screen.getByRole('button', {name: 'View results'}));

    expect(socket.emitWithAck).toHaveBeenLastCalledWith('api.call', {
        cmd: 'get-scheduled-observations', data: {observation_id: 'earlier'},
    });
    expect(await screen.findByText('IQ recording complete')).toBeVisible();
    expect(screen.getByRole('tab', {name: 'Execution Timeline'})).toHaveAttribute('aria-selected', 'true');
    expect(socket.emit).toHaveBeenCalledWith('api.call', expect.objectContaining({cmd: 'filebrowser.query',
        data: expect.objectContaining({observationId: 'earlier', sessionId: 'internal:earlier'})}), expect.any(Function));
    expect(store.getState().scheduler.dialogOpen).toBe(false);

    await user.click(screen.getByRole('tab', {name: 'Downloaded Data'}));
    await user.click(screen.getByRole('button', {name: /ISS waterfall.png/}));
    expect(screen.getByRole('img', {name: 'ISS waterfall.png'})).toHaveAttribute('src', '/files/ISS-waterfall.png');
    // Close the product preview, then the results dialog, and return to the observation details.
    await user.click(within(screen.getAllByRole('dialog').at(-1)).getByRole('button', {name: 'Close'}));
    await waitFor(() => expect(screen.queryByRole('img', {name: 'ISS waterfall.png'})).not.toBeInTheDocument());
    await user.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Close'}));
    await waitFor(() => expect(screen.getByRole('dialog', {name: 'ISS'})).toBeVisible());
    expect(screen.getByRole('region', {name: 'Scheduled task'})).toBeVisible();
});

it.each(['Open observation', 'View results'])('keeps details open when %s fails and allows retry', async button => {
    const user = userEvent.setup();
    const {store} = await renderCalendar();
    await user.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    socket.emitWithAck.mockRejectedValueOnce(new Error('timeout'));

    await user.click(screen.getByRole('button', {name: button}));

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not open the observation');
    expect(store.getState().scheduler.dialogOpen).toBe(false);
    socket.emitWithAck.mockResolvedValueOnce({success: true, data: {id: 'earlier', sessions: []}});
    await user.click(screen.getByRole('button', {name: 'Open observation'}));
    await waitFor(() => expect(store.getState().scheduler.dialogOpen).toBe(true));
});

it.each(['Open observation', 'View results'])('ignores a %s response after its calendar dialog has been closed', async button => {
    const user = userEvent.setup();
    const {store} = await renderCalendar();
    await user.click(screen.getByRole('button', {name: /ISS pass earlier/}));
    let resolveRecord;
    socket.emitWithAck.mockReturnValueOnce(new Promise(resolve => {resolveRecord = resolve;}));
    await user.click(screen.getByRole('button', {name: button}));
    expect(screen.getByRole('button', {name: 'Open observation'})).toBeDisabled();
    await user.click(within(screen.getByRole('dialog')).getAllByRole('button', {name: 'Close', exact: true}).at(-1));
    await act(async () => resolveRecord({success: true, data: {id: 'earlier', sessions: []}}));
    expect(store.getState().scheduler.dialogOpen).toBe(false);
    expect(store.getState().scheduler.selectedObservation).toBeNull();
    expect(screen.queryByRole('tab', {name: 'Execution Timeline'})).not.toBeInTheDocument();
});

it('preserves uncertain source timing without inventing precise times or empty reception fields', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue(reply([{
        id: 'gscontrol:uncertain', source: 'gscontrol', source_id: 'uncertain', kind: 'sstv',
        title: 'SSTV weekend', start: '2026-11-18', end: '2026-11-20', time_precision: 'unspecified',
        satellites: [{name: 'ISS'}], description: 'First paragraph.\n\nSecond paragraph.',
        timing_note: '18:00–20:00; timezone not published.',
    }]));
    await renderCalendar();
    const day = screen.getByLabelText('Wednesday, 18 November 2026', {selector: 'div'});
    await user.click(within(day).getByRole('button', {name: /SSTV weekend/}));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('Time or timezone unspecified')).toBeVisible();
    expect(dialog.getByText('18:00–20:00; timezone not published.')).toBeVisible();
    expect(dialog.getByText('First paragraph. Second paragraph.')).toBeVisible();
    expect(dialog.getByRole('region', {name: 'Activity window'})).toBeVisible();
    expect(dialog.queryByRole('region', {name: 'Reception'})).not.toBeInTheDocument();
    expect(dialog.queryByText(/Duration:/)).not.toBeInTheDocument();
    expect(dialog.queryByRole('link', {name: 'Open original source'})).not.toBeInTheDocument();
    expect(dialog.queryByRole('button', {name: 'Open observation'})).not.toBeInTheDocument();
});

it('shows a known start without a timing warning or an invented end in every calendar view', async () => {
    const user = userEvent.setup();
    socket.emitWithAck.mockResolvedValue(reply([{
        id: 'gscontrol:weekly', source: 'gscontrol', source_id: 'weekly', kind: 'transponder',
        title: 'XU7AMO weekly QO-100 operation', start: '2026-11-20', end: '2026-11-21',
        time_precision: 'unspecified', start_at: '2026-11-20T12:00:00Z',
        timing_note: 'Start: 2026-11-20 12:00 UTC; End time not stated; Source recurrence: Every Friday',
    }]));
    await renderCalendar();
    for (const view of ['Month', 'Week', 'Agenda']) {
        await user.click(screen.getByRole('button', {name: view, exact: true}));
        const card = screen.getByRole('button', {name: /XU7AMO weekly QO-100 operation/});
        expect(card).toHaveTextContent('21:00');
        expect(screen.queryByText('Time or timezone unspecified')).not.toBeInTheDocument();
    }
    await user.click(screen.getByRole('button', {name: /XU7AMO weekly QO-100 operation/}));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('Fri, 20 Nov 2026, 21:00')).toBeVisible();
    expect(dialog.getByText('Not specified')).toBeVisible();
    expect(dialog.queryByText('Time or timezone unspecified')).not.toBeInTheDocument();
    expect(dialog.queryByText(/Duration:/)).not.toBeInTheDocument();
    expect(dialog.queryByText('21 Nov 2026')).not.toBeInTheDocument();
});
