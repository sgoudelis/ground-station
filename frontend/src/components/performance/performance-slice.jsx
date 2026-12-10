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

import { createSlice } from '@reduxjs/toolkit';
import { updateLossTracking } from './loss-tracking.js';

const initialState = {
    dialogOpen: false,
    latestMetrics: null,
    timestamp: null,
    connected: false,
    // Per SDR and recording: loss counters and when they last rose.
    lossTracking: {},
};

const performanceSlice = createSlice({
    name: 'performance',
    initialState,
    reducers: {
        setDialogOpen: (state, action) => {
            state.dialogOpen = action.payload;
            // Monitoring is off while the dialog is closed, so a rise seen across that pause
            // could be old. Start a new baseline instead.
            state.lossTracking = {};
        },
        updateMetrics: (state, action) => {
            state.latestMetrics = action.payload;
            state.timestamp = action.payload?.timestamp || Date.now();
            state.connected = true;
            state.lossTracking = updateLossTracking(state.lossTracking, action.payload);
        },
        clearMetrics: (state) => {
            state.latestMetrics = null;
            state.timestamp = null;
            state.connected = false;
            state.lossTracking = {};
        },
    },
});

export const { setDialogOpen, updateMetrics, clearMetrics } = performanceSlice.actions;

export default performanceSlice.reducer;
