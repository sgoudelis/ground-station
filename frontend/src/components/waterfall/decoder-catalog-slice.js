// Copyright (c) 2026 Efstratios Goudelis
// SPDX-License-Identifier: GPL-3.0-or-later

import { createAsyncThunk, createSlice } from '@reduxjs/toolkit';

// These lists are used directly by every settings form.
const hasFields = (decoder) => typeof decoder?.name === 'string'
    && Array.isArray(decoder.parameters)
    && decoder.parameters.every((field) => typeof field?.key === 'string'
        && Array.isArray(field.options) && Array.isArray(field.suggestions)
        && Array.isArray(field.value_labels));

/** What each backend decoder declares, and why any decoder could not be loaded. */
export const fetchDecoderCatalog = createAsyncThunk(
    'decoderCatalog/fetch',
    async ({ socket }, { rejectWithValue }) => {
        const reply = await socket.emitWithAck('api.call', { cmd: 'decoders.list', data: null });
        if (!reply?.success) return rejectWithValue(reply?.error);
        // A partial response must not replace a working list with missing form data.
        const { decoders, unavailable } = reply.data ?? {};
        if (!Array.isArray(decoders) || !Array.isArray(unavailable)
            || !decoders.every(hasFields)
            || !unavailable.every((entry) => typeof entry?.name === 'string')) {
            return rejectWithValue(reply.error);
        }
        return reply.data;
    }
);

const decoderCatalogSlice = createSlice({
    name: 'decoderCatalog',
    // A failed request keeps the last list. `loaded` tells an empty list from none yet.
    initialState: { decoders: [], unavailable: [], loaded: false },
    reducers: {},
    extraReducers: (builder) => {
        // Reconnecting can start a second request before the first one finishes.
        builder.addCase(fetchDecoderCatalog.pending, (state, { meta }) => {
            state.requestId = meta.requestId;
        });
        builder.addCase(fetchDecoderCatalog.rejected, (state, { meta }) => {
            if (state.requestId === meta.requestId) delete state.requestId;
        });
        builder.addCase(fetchDecoderCatalog.fulfilled, (state, { payload, meta }) => {
            if (meta.requestId !== state.requestId) return;
            return { decoders: payload.decoders, unavailable: payload.unavailable, loaded: true };
        });
    },
});

export default decoderCatalogSlice.reducer;
