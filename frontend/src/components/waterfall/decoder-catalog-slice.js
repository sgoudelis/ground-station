// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import { createAsyncThunk, createSlice } from '@reduxjs/toolkit';

/** What each backend decoder declares, and why any decoder could not be loaded. */
export const fetchDecoderCatalog = createAsyncThunk(
    'decoderCatalog/fetch',
    async ({ socket }, { rejectWithValue }) => {
        const reply = await socket.emitWithAck('api.call', { cmd: 'decoders.list', data: null });
        return reply.success ? reply.data : rejectWithValue(reply.error);
    }
);

const decoderCatalogSlice = createSlice({
    name: 'decoderCatalog',
    // A failed request keeps the last list. `loaded` tells an empty list from none yet.
    initialState: { decoders: [], unavailable: [], loaded: false },
    reducers: {},
    extraReducers: (builder) => {
        builder.addCase(fetchDecoderCatalog.fulfilled, (state, { payload }) => ({
            decoders: payload.decoders,
            unavailable: payload.unavailable,
            loaded: true,
        }));
    },
});

export default decoderCatalogSlice.reducer;
