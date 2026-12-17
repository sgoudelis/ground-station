import React from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { Provider } from 'react-redux';
import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import '../../i18n/config.js';
import schedulerReducer from './scheduler-slice.jsx';
import ObservationsTable from './observations-table.jsx';
import MonitoredSatellitesTable from './monitored-satellites-table.jsx';

vi.mock('../common/socket.jsx', () => ({ useSocket: () => ({ socket: null }) }));
vi.mock('../../hooks/useUserTimeSettings.jsx', () => ({
    useUserTimeSettings: () => ({ timezone: 'UTC', locale: 'en' }),
}));
vi.mock('./observations-timeline-svg.jsx', () => ({ default: () => null }));
vi.mock('./observations-table-settings-dialog.jsx', () => ({ default: () => null }));
vi.mock('./observation-data-dialog.jsx', () => ({ default: () => null }));
vi.mock('@mui/x-data-grid', () => ({
    gridClasses: { cell: 'MuiDataGrid-cell', columnHeader: 'MuiDataGrid-columnHeader' },
    DataGrid: ({ rows, columns }) => rows.map((row) => (
        <div key={row.id}>{columns.find((column) => column.field === 'sdr').renderCell({ row })}</div>
    )),
}));

const sdrs = [{ id: 'hf', type: 'airspyhf' }, { id: 'rtl', type: 'rtlsdrusbv3' }];
const item = (id, sdrId) => ({
    id, enabled: true, status: 'scheduled', satellite: { name: 'Test satellite' },
    pass: { event_start: '2026-11-06T12:00:00Z' },
    sessions: [{ sdr: { id: sdrId, name: sdrId, center_frequency: 7100000, gain: 8, antenna_port: 'RX' } }],
});

it.each([
    ['observations', ObservationsTable, 'observations'],
    ['monitored satellites', MonitoredSatellitesTable, 'monitoredSatellites'],
])('the %s table shows the HF+ step as attenuation in dB', (_name, Table, key) => {
    const store = configureStore({
        reducer: { scheduler: schedulerReducer, sdrs: () => ({ sdrs }), rotators: () => ({ rotators: [] }) },
        preloadedState: { scheduler: {
            ...schedulerReducer(undefined, { type: '@@INIT' }), [key]: [item('one', 'hf'), item('two', 'rtl')],
        } },
    });
    render(<Provider store={store}><Table /></Provider>);

    expect(screen.getByText('hf • 7.10MHz • 48dB att. • RX')).toBeInTheDocument();
    expect(screen.getByText('rtl • 7.10MHz • 8dB • RX')).toBeInTheDocument();
});
