import React, {StrictMode, useState} from 'react';
import {act, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {createMemoryRouter, Outlet, RouterProvider} from 'react-router';
import {describe, expect, it, vi} from 'vitest';
import '../../i18n/config.js';
import {DialogNavigationProvider, useDialogGuard, useDialogLauncher, useDialogNavigation, useDialogSelection} from './dialog-navigation.jsx';
import {decodeDialogPath, encodeDialogPath, withDialogRoutes} from './dialog-routes.js';

function Editor() {
    const [value, setValue] = useState('');
    const navigation = useDialogNavigation();
    useDialogGuard(Boolean(value));
    return <><input aria-label="Draft" value={value} onChange={event => setValue(event.target.value)} />
        <button onClick={() => navigation.close({force: true})}>Save</button></>;
}

function Page({onMount}) {
    React.useEffect(() => {onMount?.();}, [onMount]);
    const navigation = useDialogNavigation();
    const [launch, setLaunch] = useState(false);
    const [image, selectImage] = useDialogSelection('image', [{filename: 'a/b #1.png'}]);
    useDialogLauncher({open: launch, type: 'satellites', id: 25544, props: {}, onClose: () => setLaunch(false)});
    return <>
        <input aria-label="Page filter" defaultValue="" />
        <button onClick={() => navigation.open('items', 'observation:pass.gsobs')}>Open folder</button>
        <button onClick={() => navigation.open('artifacts', 'decoded/image #1%.png')}>Open image</button>
        <button onClick={() => navigation.open('observations', 'obs-1', {}, {view: 'results'})}>Results</button>
        <button onClick={() => setLaunch(true)}>Satellite</button>
        <button onClick={navigation.close}>Close</button>
        <button onClick={() => selectImage({filename: 'a/b #1.png'})}>Select image</button>
        <button onClick={() => selectImage(null)}>Close image</button>
        <div data-testid="selected-image">{image?.filename}</div>
        <output>{JSON.stringify(navigation.dialogs)}</output>
        {navigation.dialogs?.some(dialog => dialog.type === 'observations') && <Editor />}
    </>;
}

async function setup(initialEntries = ['/files'], strict = false) {
    const onMount = vi.fn();
    const router = createMemoryRouter(withDialogRoutes([{
        Component: () => <DialogNavigationProvider><Outlet /></DialogNavigationProvider>,
        children: [{path: 'files', lazy: async () => ({Component: () => <Page onMount={onMount} />})},
            {path: 'scheduler/:tab?', lazy: async () => ({Component: Page})}],
    }]), {initialEntries});
    const app = <RouterProvider router={router} />;
    render(strict ? <StrictMode>{app}</StrictMode> : app);
    await screen.findByLabelText('Page filter');
    return {router, onMount};
}

describe('dialog history', () => {
    it('preserves the mounted page and filters through Back, Forward and nested Close', async () => {
        const {router, onMount} = await setup();
        fireEvent.change(screen.getByLabelText('Page filter'), {target: {value: 'ISS'}});
        fireEvent.click(screen.getByText('Open folder'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files/observation%3Apass.gsobs'));
        fireEvent.click(screen.getByText('Open image'));
        await waitFor(() => expect(router.state.location.pathname).toContain('/artifacts/decoded%2Fimage%20%231%25.png'));
        expect(JSON.parse(screen.getByRole('status').textContent)).toHaveLength(2);
        await act(() => router.navigate(-1));
        expect(JSON.parse(screen.getByRole('status').textContent)).toEqual([{type: 'items', id: 'observation:pass.gsobs'}]);
        await act(() => router.navigate(1));
        expect(JSON.parse(screen.getByRole('status').textContent)).toHaveLength(2);
        fireEvent.click(screen.getByText('Close'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files/observation%3Apass.gsobs'));
        fireEvent.click(screen.getByText('Close'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files'));
        expect(screen.getByLabelText('Page filter')).toHaveValue('ISS');
        expect(onMount).toHaveBeenCalledTimes(1);
    });

    it('closes a pasted nested URL to its parent without leaving the app', async () => {
        const {router} = await setup(['/files/observation%3Apass.gsobs/artifacts/decoded%2Fimage.png?date=2026-11-18']);
        fireEvent.click(screen.getByText('Close'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files/observation%3Apass.gsobs'));
        expect(router.state.location.search).toBe('?date=2026-11-18');
        fireEvent.click(screen.getByText('Close'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files'));
    });

    it('adds a single entry from existing dialog launchers under StrictMode', async () => {
        const {router} = await setup(['/files'], true);
        fireEvent.click(screen.getByText('Satellite'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/files/satellites/25544'));
        await act(() => router.navigate(-1));
        expect(router.state.location.pathname).toBe('/files');
        await act(() => router.navigate(1));
        expect(router.state.location.pathname).toBe('/files/satellites/25544');
    });

    it('uses the observations tab as the parent of observation results', async () => {
        const {router} = await setup(['/scheduler/observations']);
        fireEvent.click(screen.getByText('Results'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/scheduler/observations/obs-1/results'));
        fireEvent.click(screen.getByText('Close'));
        await waitFor(() => expect(router.state.location.pathname).toBe('/scheduler/observations'));
    });

    it('protects unsaved drafts on Back and lets a successful save close without prompting', async () => {
        const {router} = await setup(['/scheduler/observations']);
        const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
        try {
            fireEvent.click(screen.getByText('Results'));
            fireEvent.change(await screen.findByLabelText('Draft'), {target: {value: 'Unsaved name'}});
            await act(() => router.navigate(-1));
            expect(router.state.location.pathname).toBe('/scheduler/observations/obs-1/results');
            expect(screen.getByLabelText('Draft')).toHaveValue('Unsaved name');
            expect(confirm).toHaveBeenCalledTimes(1);
            fireEvent.click(screen.getByText('Save'));
            await waitFor(() => expect(router.state.location.pathname).toBe('/scheduler/observations'));
            expect(confirm).toHaveBeenCalledTimes(1);
        } finally {confirm.mockRestore();}
    });

    it('gives nested image selections history without replacing their resource URL', async () => {
        const {router} = await setup(['/files/decoded%3Ameteor']);
        fireEvent.click(screen.getByText('Select image'));
        await waitFor(() => expect(screen.getByTestId('selected-image')).toHaveTextContent('a/b #1.png'));
        expect(router.state.location.pathname).toBe('/files/decoded%3Ameteor');
        await act(() => router.navigate(-1));
        expect(screen.getByTestId('selected-image')).toBeEmptyDOMElement();
        await act(() => router.navigate(1));
        expect(screen.getByTestId('selected-image')).toHaveTextContent('a/b #1.png');
        fireEvent.click(screen.getByText('Close image'));
        await waitFor(() => expect(router.state.location.search).toBe(''));
        expect(router.state.location.pathname).toBe('/files/decoded%3Ameteor');
    });

    it('closes a pasted image selection by replacing its query parameter', async () => {
        const {router} = await setup(['/files/decoded%3Ameteor?image=a%2Fb+%231.png']);
        expect(screen.getByTestId('selected-image')).toHaveTextContent('a/b #1.png');
        fireEvent.click(screen.getByText('Close image'));
        await waitFor(() => expect(router.state.location.search).toBe(''));
        expect(router.state.location.pathname).toBe('/files/decoded%3Ameteor');
    });
});

describe('dialog paths', () => {
    it('round-trips encoded identifiers without treating their contents as routes', () => {
        const dialogs = [{type: 'items', id: 'observation:pass.gsobs'}, {type: 'artifacts', id: 'decoded/a/b #?%.png'}];
        expect(decodeDialogPath(encodeDialogPath(dialogs, '/files'), '/files')).toEqual(dialogs);
    });
    it.each(['/unknown/123', '/satellites', '/items/%ZZ', '/artifacts/outside.png'])('rejects malformed or unowned paths: %s', path => {
        expect(decodeDialogPath(path)).toBeNull();
    });
});
