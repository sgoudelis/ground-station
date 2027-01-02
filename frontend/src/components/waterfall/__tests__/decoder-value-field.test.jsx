import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import '../../../i18n/config.js';
import { declareDecoders } from '../../../test/decoder-catalog.js';
import { getDecoderParameters } from '../decoder-parameters.js';
import { DecoderValueField } from '../decoder-value-field.jsx';

beforeEach(declareDecoders);

function renderField(definition, value, props = {}) {
    const onChange = vi.fn();
    const Form = () => {
        const [current, setCurrent] = React.useState(value);
        return <DecoderValueField definition={definition} value={current} {...props}
            onChange={(next) => { onChange(next); setCurrent(next); }} />;
    };
    render(<Form />);
    const input = screen.getByRole(definition.type === 'number' ? 'spinbutton' : 'textbox', { name: definition.label });
    return { input, type: (text) => {
        fireEvent.change(input, { target: { value: text } });
        return onChange.mock.lastCall[0];
    } };
}
const declared = (key) => getDecoderParameters('beacon')[`beacon_${key}`];

describe('decoder value field', () => {
    it('takes a number within its limits and keeps a cleared field empty', () => {
        const { input, type } = renderField(declared('window'), 4);
        expect(input).toHaveValue(4);
        expect(input).toHaveAttribute('step', '1');
        expect(screen.getByText('Only in fast mode')).toBeVisible();
        expect(input).not.toHaveAttribute('placeholder');

        expect(type('9')).toBe(9);
        expect(input).toBeValid();
        expect(type('10')).toBe(10);
        expect(input).toBeInvalid();
        expect(screen.getByText('Enter a whole number between 1 and 9.')).toBeVisible();
        expect(type('')).toBe('');
        expect(input).toHaveValue(null);
        expect(input).toBeInvalid();
    });

    it('takes a fractional number and names the limits it has', () => {
        const { input, type } = renderField(declared('shift'), 0.5);
        expect(input).toHaveAttribute('step', 'any');
        expect(type('2.50')).toBe(2.5);
        expect(input.value).toBe('2.50');
        expect(input).toBeValid();
        type('0');
        expect(screen.getByText('Enter a number (> 0, ≤ 10)')).toBeVisible();
    });

    it('describes a whole number with one limit or none', () => {
        const { type } = renderField({ ...declared('depth'), min: 2 }, 3);
        type('1');
        expect(screen.getByText('Enter a whole number (≥ 2)')).toBeVisible();
    });

    it('leaves an empty optional value to the decoder', () => {
        const { input, type } = renderField(declared('gain'), null);
        expect(input).toHaveValue(null);
        expect(input).toHaveAttribute('placeholder', 'Auto');
        // The label would cover the placeholder otherwise.
        expect(screen.getByText('Gain', { selector: 'label' })).toHaveAttribute('data-shrink', 'true');
        expect(input).toBeValid();
        expect(type('-3.5')).toBe(-3.5);
        expect(type('')).toBe(null);
        expect(input).toBeValid();
    });

    it('may be left unspecified where the value itself is optional', () => {
        const { input, type } = renderField(declared('window'), '', { optional: true });
        expect(input).toHaveAttribute('placeholder', 'Unspecified');
        expect(input).toBeValid();
        expect(type('0')).toBe(0);
        expect(input).toBeInvalid();
    });

    it('takes a text, and asks for one that has no value', () => {
        const { input, type } = renderField(declared('call'), null);
        expect(input).toBeInvalid();
        expect(screen.getByText('Enter a value')).toBeVisible();
        expect(type('W1AW')).toBe('W1AW');
        expect(input).toHaveValue('W1AW');
        expect(type('')).toBe('');
        expect(input).toBeValid();
    });

    it('takes whole numbers separated by commas and keeps what is typed', () => {
        const { input, type } = renderField(declared('words'), [18]);
        expect(input).toHaveValue('18');
        expect(type('18,')).toBe('18,');
        expect(input).toHaveValue('18,');
        expect(screen.getByText('Enter up to 2 whole numbers separated by commas (≥ 0, ≤ 255)')).toBeVisible();
        expect(type('18,  52')).toEqual([18, 52]);
        expect(input).toHaveValue('18,  52');
        expect(input).toBeValid();
        expect(type('1, 2, 3')).toEqual([1, 2, 3]);
        expect(input).toBeInvalid();
        expect(type('-1')).toEqual([-1]);
        expect(input).toBeInvalid();
        expect(type('')).toEqual([]);
        expect(input).toBeValid();
    });

    it('asks for a list of any length when none is declared', () => {
        const { type } = renderField({ ...declared('words'), longest: undefined, min: undefined, max: undefined }, [1]);
        type('one');
        expect(screen.getByText('Enter whole numbers separated by commas')).toBeVisible();
    });

    it('shows a value that changes from outside', () => {
        const definition = declared('words');
        const { rerender } = render(<DecoderValueField definition={definition} value={[18]} onChange={vi.fn()} />);
        fireEvent.change(screen.getByRole('textbox'), { target: { value: '7' } });
        rerender(<DecoderValueField definition={definition} value={[43, 1]} onChange={vi.fn()} />);
        expect(screen.getByRole('textbox')).toHaveValue('43, 1');
    });
});
