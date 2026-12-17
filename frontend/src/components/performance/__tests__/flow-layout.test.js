import { describe, expect, it } from 'vitest';
import { createFlowFromMetrics, preserveNodePositions } from '../flow-layout.js';

describe('audio source browser connections', () => {
    const sourceId = 'receiving-123';
    const createMetrics = (recipients = ['browser-1']) => ({
        sdrs: {
            'sdr-1': {
                broadcasters: {
                    [`audio_${sourceId}_vfo3`]: {
                        broadcaster_type: 'audio',
                        session_id: sourceId,
                        vfo_number: 3,
                        connections: [{ target_type: 'audio_streamer', target_id: `web_audio_${sourceId}` }],
                        rates: { messages_broadcast_per_sec: 45 },
                    },
                },
            },
        },
        sessions: Object.fromEntries(['browser-1', 'browser-2'].map(session_id => [
            session_id, { session_id, client_ip: session_id },
        ])),
        audio_streamers: {
            [`web_audio_${sourceId}`]: {
                session_id: sourceId,
                connections: recipients.map(target_id => ({ target_type: 'browser', target_id })),
                stats: { audio_chunks_in: 90, messages_emitted: 90, last_activity: 1234 },
                rates: { audio_chunks_in_per_sec: 45, messages_emitted_per_sec: 45 },
            },
        },
    });
    const browserEdges = (graph, streamer) => graph.edges.filter(edge => edge.source === streamer.id)
        .map(edge => graph.nodes.find(node => node.id === edge.target).data.component.session_id)
        .sort();

    it('connects the broadcaster through its receiving-session streamer to the subscribed browser', () => {
        const graph = createFlowFromMetrics(createMetrics());
        const broadcaster = graph.nodes.find(node => node.data.type === 'broadcaster');
        const streamer = graph.nodes.find(node => node.data.type === 'streamer');
        const browser = graph.nodes.find(node => node.data.component.session_id === 'browser-1');
        const unrelatedBrowser = graph.nodes.find(node => node.data.component.session_id === 'browser-2');

        expect(graph.edges).toContainEqual(expect.objectContaining({
            source: broadcaster.id, target: streamer.id, animated: true,
        }));
        expect(browserEdges(graph, streamer)).toEqual(['browser-1']);
        expect(browser.data.component.stats.audio_chunks_in).toBe(90);
        expect(browser.data.component.rates.messages_emitted_per_sec).toBe(45);
        expect(unrelatedBrowser.data.component.stats.audio_chunks_in).toBe(0);
    });

    it('connects shared streams to every subscribed browser', () => {
        const graph = createFlowFromMetrics(createMetrics(['browser-1', 'browser-2']));
        const streamer = graph.nodes.find(node => node.data.type === 'streamer');

        expect(browserEdges(graph, streamer)).toEqual(['browser-1', 'browser-2']);
    });

    it('keeps detached sources connected to their broadcaster without inventing a listener', () => {
        const graph = createFlowFromMetrics(createMetrics([]));
        const streamer = graph.nodes.find(node => node.data.type === 'streamer');

        expect(browserEdges(graph, streamer)).toEqual([]);
        expect(graph.edges.some(edge => edge.target === streamer.id)).toBe(true);
    });

    it('sums multiple subscribed sources and uses the latest activity for browser metrics', () => {
        const metrics = createMetrics();
        metrics.audio_streamers['web_audio_internal:continuous-1'] = {
            session_id: 'internal:continuous-1',
            connections: [{ target_type: 'browser', target_id: 'browser-1' }],
            stats: { audio_chunks_in: 10, messages_emitted: 10, last_activity: 1230 },
            rates: { audio_chunks_in_per_sec: 5, messages_emitted_per_sec: 5 },
        };
        const graph = createFlowFromMetrics(metrics);
        const browser = graph.nodes.find(node => node.data.component.session_id === 'browser-1');

        expect(graph.edges.filter(edge => edge.target === browser.id)).toHaveLength(2);
        expect(browser.data.component.stats.audio_chunks_in).toBe(100);
        expect(browser.data.component.stats.last_activity).toBe(1234);
        expect(browser.data.component.rates.messages_emitted_per_sec).toBe(50);
    });

    it('still connects legacy metrics without explicit recipient connections', () => {
        const metrics = createMetrics();
        metrics.audio_streamers = {
            'web_audio_browser-1': {
                session_id: 'browser-1',
                stats: { audio_chunks_in: 90 },
                rates: { audio_chunks_in_per_sec: 45 },
            },
        };
        const graph = createFlowFromMetrics(metrics);
        const streamer = graph.nodes.find(node => node.data.type === 'streamer');

        expect(browserEdges(graph, streamer)).toEqual(['browser-1']);
    });

    it('honors an explicitly empty recipient list even when the source ID is a browser ID', () => {
        const metrics = createMetrics();
        metrics.audio_streamers = {
            'web_audio_browser-1': { session_id: 'browser-1', connections: [] },
        };
        const graph = createFlowFromMetrics(metrics);
        const streamer = graph.nodes.find(node => node.data.type === 'streamer');

        expect(browserEdges(graph, streamer)).toEqual([]);
    });

    it('routes direct demodulator output to its source streamer rather than the first streamer', () => {
        const metrics = createMetrics();
        metrics.sdrs['sdr-1'].demodulators = {
            [`${sourceId}_vfo1`]: {
                type: 'FMDemodulator',
                connections: [{ target_type: 'audio_streamer', target_id: `web_audio_${sourceId}` }],
                rates: { audio_chunks_out_per_sec: 45 },
            },
        };
        metrics.audio_streamers = {
            'web_audio_browser-2': { session_id: 'browser-2' },
            ...metrics.audio_streamers,
        };
        const graph = createFlowFromMetrics(metrics);
        const demodulator = graph.nodes.find(node => node.data.type === 'demodulator');
        const streamer = graph.nodes.find(node => node.data.type === 'streamer'
            && node.data.component.session_id === sourceId);

        expect(graph.edges.filter(edge => edge.source === demodulator.id)).toEqual([
            expect.objectContaining({ target: streamer.id, animated: true }),
        ]);
    });
});

describe('decoder browser connections', () => {
    const observationSession = 'internal:obs-123:sdr-1';

    const createGraph = (decoders) => createFlowFromMetrics({
        sdrs: { 'sdr-1': { decoders } },
        sessions: {
            'browser-1': { session_id: 'browser-1', client_ip: '192.168.1.1' },
            'browser-2': { session_id: 'browser-2', client_ip: '192.168.1.2' },
        },
        audio_streamers: {
            'web_audio_browser-1': {
                session_id: 'browser-1',
                stats: {},
                rates: {},
            },
        },
    });

    const getBrowserEdges = (graph, decoderKey) => {
        const decoder = graph.nodes.find(node => node.data.component.decoder_id === decoderKey);
        return graph.edges.filter(edge => edge.source === decoder.id &&
            graph.nodes.find(node => node.id === edge.target)?.data.type === 'browser');
    };

    const getBrowserSessions = (graph, edges) => edges.map(edge =>
        graph.nodes.find(node => node.id === edge.target).data.component.session_id
    ).sort();

    it('connects every observation VFO to all connected browsers through one output handle', () => {
        const decoders = Object.fromEntries([1, 2, 3].map(vfo => {
            const key = `${observationSession}_vfo${vfo}`;
            return [key, {
                type: vfo === 1 ? 'SSTVDecoder' : 'GMSKDecoder',
                session_id: observationSession,
                decoder_id: key,
                vfo_number: vfo,
                rates: { data_messages_out_per_sec: 1 },
            }];
        }));
        const graph = createGraph(decoders);

        Object.keys(decoders).forEach(key => {
            const edges = getBrowserEdges(graph, key);
            expect(getBrowserSessions(graph, edges)).toEqual(['browser-1', 'browser-2']);
            expect(edges.every(edge => edge.animated)).toBe(true);
            expect(edges.map(edge => edge.sourceHandle)).toEqual(['output-0', 'output-0']);
        });
    });

    it('connects user decoders only to their owning browser', () => {
        const decoders = Object.fromEntries(['browser-1', 'browser-2', 'disconnected-browser'].map(session => {
            const key = `${session}_vfo1`;
            return [key, { type: 'GMSKDecoder', session_id: session, decoder_id: key }];
        }));
        const graph = createGraph(decoders);

        expect(getBrowserSessions(graph, getBrowserEdges(graph, 'browser-1_vfo1'))).toEqual(['browser-1']);
        expect(getBrowserSessions(graph, getBrowserEdges(graph, 'browser-2_vfo1'))).toEqual(['browser-2']);
        expect(getBrowserEdges(graph, 'disconnected-browser_vfo1')).toEqual([]);
    });

    it('keeps observation connections visible when no decoder messages are flowing', () => {
        const key = `${observationSession}_vfo1`;
        const graph = createGraph({
            [key]: {
                type: 'SSTVDecoder',
                session_id: observationSession,
                decoder_id: key,
                rates: { data_messages_out_per_sec: 0 },
            },
        });
        const edges = getBrowserEdges(graph, key);

        expect(getBrowserSessions(graph, edges)).toEqual(['browser-1', 'browser-2']);
        expect(edges.every(edge => !edge.animated)).toBe(true);
    });
});

describe('preserveNodePositions', () => {
    it('keeps manually positioned nodes in place while applying fresh metric data', () => {
        const currentNodes = [
            { id: 'worker', position: { x: 640, y: 120 }, data: { rate: 1 } },
            { id: 'decoder', position: { x: 920, y: 360 }, data: { rate: 2 } },
        ];
        const nextNodes = [
            { id: 'worker', position: { x: 50, y: 50 }, data: { rate: 3 } },
            { id: 'decoder', position: { x: 250, y: 50 }, data: { rate: 4 } },
            { id: 'new-node', position: { x: 450, y: 50 }, data: { rate: 5 } },
        ];

        const nodes = preserveNodePositions(nextNodes, currentNodes);

        expect(nodes).toEqual([
            { id: 'worker', position: { x: 640, y: 120 }, data: { rate: 3 } },
            { id: 'decoder', position: { x: 920, y: 360 }, data: { rate: 4 } },
            { id: 'new-node', position: { x: 450, y: 50 }, data: { rate: 5 } },
        ]);
    });
});
