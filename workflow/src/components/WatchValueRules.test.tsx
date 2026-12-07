import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../lib/api', () => ({
	call: vi.fn(),
	fetchFieldCatalog: vi.fn(),
	invalidateMetadataCaches: vi.fn(),
	searchDoctypes: vi.fn(),
	searchLink: vi.fn().mockResolvedValue([]),
}))

import { WatchValueRules } from './Inspector'

const fields = [
	{ fieldname: 'status', label: 'Status', fieldtype: 'Select', options: '\nLead\nOpen\nReplied' },
	{ fieldname: 'company_name', label: 'Organization Name', fieldtype: 'Data' },
]

describe('changed-value rules (WF-14)', () => {
	it('offers the options of a Select field for the old and the new value', () => {
		const onChange = vi.fn()
		render(<WatchValueRules watched={['status']} value={{}} fields={fields} onChange={onChange} />)
		expect(screen.getByText('Status')).toBeInTheDocument()
		fireEvent.change(screen.getByLabelText('Status from'), { target: { value: 'Lead' } })
		expect(onChange).toHaveBeenCalledWith({ status: { from: 'Lead' } })
		fireEvent.change(screen.getByLabelText('Status to'), { target: { value: 'Open' } })
		expect(onChange).toHaveBeenLastCalledWith({ status: { to: 'Open' } })
	})

	it('keeps free text for other field types', () => {
		const onChange = vi.fn()
		render(<WatchValueRules watched={['company_name']} value={{}} fields={fields} onChange={onChange} />)
		fireEvent.change(screen.getAllByPlaceholderText('from (any)')[0], { target: { value: 'Acme' } })
		expect(onChange).toHaveBeenCalledWith({ company_name: { from: 'Acme' } })
	})
})
