import React from 'react';
import {act, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {configureStore} from '@reduxjs/toolkit';
import {Provider, useDispatch} from 'react-redux';
import {createMemoryRouter, Outlet, RouterProvider} from 'react-router';
import {beforeEach, expect, it, vi} from 'vitest';
import '../../i18n/config.js';
import {DialogNavigationProvider, useDialogNavigation} from './dialog-navigation.jsx';
import {withDialogRoutes} from './dialog-routes.js';
import RouteDialogHost from './route-dialog-host.jsx';
import SchedulerDialogHost from '../scheduler/scheduler-dialog-host.jsx';
import schedulerReducer, {setDialogOpen, setSelectedObservation} from '../scheduler/scheduler-slice.jsx';

const {socket} = vi.hoisted(() => ({socket: {timeout: vi.fn(), emitWithAck: vi.fn()}}));
vi.mock('./socket.jsx', () => ({useSocket: () => ({socket})}));
vi.mock('../satellites/satellite-info-page.jsx', () => ({
    SatelliteInfoDialog: ({satelliteData, onClose, open}) => <div hidden={!open} role="dialog" aria-label="Satellite details">
        {satelliteData.name}<button onClick={onClose}>Close satellite</button></div>,
}));
vi.mock('../scheduler/observation-data-dialog.jsx', () => ({
    default: ({observation, onClose}) => <div role="dialog" aria-label="Observation results">
        {observation.name}<button onClick={onClose}>Close results</button></div>,
}));
vi.mock('../scheduler/observation-form-dialog.jsx', () => ({
    default: ({routeObservation, onRouteClose, routeActive = true}) => {
        const navigation = useDialogNavigation();
        return <div hidden={!routeActive} role="dialog" aria-label="Observation editor">
        <input aria-label="Observation name" defaultValue={routeObservation?.name || ''} />
        <button onClick={() => navigation.open('satellites', 25544)}>Inspect satellite</button>
        <button onClick={onRouteClose}>Close editor</button></div>;
    },
}));
vi.mock('../scheduler/monitored-satellite-dialog.jsx', () => ({default: () => null}));

function Page() {
    const dispatch = useDispatch();
    return <><input aria-label="Background filter" defaultValue="ISS" />
        <button onClick={() => {
            dispatch(setSelectedObservation({name: 'Scheduled from map', satellite: {norad_id: 25544}}));
            dispatch(setDialogOpen(true));
        }}>Schedule from map</button></>;
}

async function setup(path) {
    const store = configureStore({reducer: {scheduler: schedulerReducer, earthViewTrack: () => ({})}});
    const router = createMemoryRouter(withDialogRoutes([{
        Component: () => <DialogNavigationProvider><Outlet /><SchedulerDialogHost /><RouteDialogHost /></DialogNavigationProvider>,
        children: [{path: 'earthview', lazy: async () => ({Component: Page})}],
    }]), {initialEntries: [path]});
    render(<Provider store={store}><RouterProvider router={router} /></Provider>);
    await screen.findByLabelText('Background filter');
    return {router, store};
}

beforeEach(() => {
    socket.timeout.mockReset().mockReturnValue(socket);
    socket.emitWithAck.mockReset().mockImplementation((_event, {cmd, data}) => Promise.resolve({success: true,
        data: cmd === 'get-satellite' ? {details: {norad_id: data, name: `Satellite ${data}`}}
            : {id: data.observation_id, name: `Observation ${data.observation_id}`},
    }));
});

it('fetches a pasted satellite URL and closes to its page', async () => {
    const {router} = await setup('/earthview/satellites/25544');
    await screen.findByText('Satellite 25544');
    expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {cmd: 'get-satellite', data: 25544});
    fireEvent.click(screen.getByText('Close satellite'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/earthview'));
    expect(screen.getByLabelText('Background filter')).toHaveValue('ISS');
});

it.each(['', '/results'])('hydrates an observation URL %s without preloaded Redux observations', async suffix => {
    const {router} = await setup(`/earthview/observations/obs-1${suffix}`);
    await screen.findByRole('dialog', {name: suffix ? 'Observation results' : 'Observation editor'});
    if (!suffix) expect(screen.getByLabelText('Observation name')).toHaveValue('Observation obs-1');
    expect(socket.emitWithAck).toHaveBeenCalledWith('api.call', {cmd: 'get-scheduled-observations', data: {observation_id: 'obs-1'}});
    await act(() => router.navigate('/earthview'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('turns the existing scheduler action into a URL and preserves a new observation template', async () => {
    const {router, store} = await setup('/earthview');
    fireEvent.click(screen.getByText('Schedule from map'));
    await screen.findByRole('dialog', {name: 'Observation editor'});
    expect(router.state.location.pathname).toBe('/earthview/observations/new');
    expect(screen.getByLabelText('Observation name')).toHaveValue('Scheduled from map');
    expect(store.getState().scheduler.dialogOpen).toBe(false);
    await act(() => router.navigate(-1));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await act(() => router.navigate(1));
    expect(await screen.findByLabelText('Observation name')).toHaveValue('Scheduled from map');
});

it('ignores a late satellite reply after Back and a different selection', async () => {
    let reply;
    socket.emitWithAck.mockImplementationOnce(() => new Promise(resolve => {reply = resolve;}));
    const {router} = await setup('/earthview/satellites/1');
    await waitFor(() => expect(reply).toBeTypeOf('function'));
    await act(() => router.navigate('/earthview/satellites/2'));
    await screen.findByText('Satellite 2');
    await act(async () => reply({success: true, data: {details: {norad_id: 1, name: 'Stale satellite'}}}));
    expect(screen.getByText('Satellite 2')).toBeInTheDocument();
    expect(screen.queryByText('Stale satellite')).not.toBeInTheDocument();
});

it('preserves an observation draft while a child satellite route is open', async () => {
    const {router} = await setup('/earthview/observations/obs-1');
    await screen.findByRole('dialog', {name: 'Observation editor'});
    fireEvent.change(screen.getByLabelText('Observation name'), {target: {value: 'Unsaved draft'}});
    fireEvent.click(screen.getByText('Inspect satellite'));
    await screen.findByRole('dialog', {name: 'Satellite details'});
    await act(() => router.navigate(-1));
    await screen.findByRole('dialog', {name: 'Observation editor'});
    expect(screen.getByLabelText('Observation name')).toHaveValue('Unsaved draft');
});

it('shows a closable error when the requested resource no longer exists', async () => {
    socket.emitWithAck.mockResolvedValue({success: false, error: 'Missing resource'});
    const {router} = await setup('/earthview/observations/deleted/results');
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', {name: 'Close'}));
    await waitFor(() => expect(router.state.location.pathname).toBe('/earthview'));
});
