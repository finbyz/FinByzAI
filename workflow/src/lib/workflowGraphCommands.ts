import type { NodeCatalogItem, Position, WorkflowEdge, WorkflowGraph, WorkflowNode } from '../types'

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalize)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, item]) => [key, canonicalize(item)]),
    )
  }
  return value
}

export function canonicalValue(value: unknown): string {
  return JSON.stringify(canonicalize(value))
}

export function executionGraphValue(graph: WorkflowGraph): unknown {
  return {
    ...graph,
    nodes: graph.nodes
      .map(({ position: _position, ...node }) => node)
      .sort((left, right) => left.id.localeCompare(right.id) || canonicalValue(left).localeCompare(canonicalValue(right))),
    edges: [...graph.edges]
      .sort((left, right) => left.id.localeCompare(right.id) || canonicalValue(left).localeCompare(canonicalValue(right))),
  }
}

export function sameExecutionGraph(left: WorkflowGraph, right: WorkflowGraph): boolean {
  return canonicalValue(executionGraphValue(left)) === canonicalValue(executionGraphValue(right))
}

export function replaceWorkflowTrigger(graph: WorkflowGraph, item: NodeCatalogItem): WorkflowGraph {
  if (!item.type.startsWith('trigger.')) return graph

  const triggerIndex = graph.nodes.findIndex((node) => node.id === graph.start_node_id && node.type.startsWith('trigger.'))
  if (triggerIndex < 0 || graph.nodes[triggerIndex].type === item.type) return graph

  const nodes = [...graph.nodes]
	  nodes[triggerIndex] = {
    ...nodes[triggerIndex],
    type: item.type,
	    type_version: item.type_version || 1,
    config: structuredClone(item.default_config),
  }

  return { ...graph, nodes }
}

export function removeWorkflowNodes(graph: WorkflowGraph, nodeIds: string[]): WorkflowGraph {
  const removed = new Set(nodeIds.filter((nodeId) => nodeId !== graph.start_node_id))
  if (!removed.size || !graph.nodes.some((node) => removed.has(node.id))) return graph

	const boundaryIncoming = graph.edges.filter((edge) => !removed.has(edge.source) && removed.has(edge.target))
	const outsideTargets = (nodeId: string, visited = new Set<string>()): Set<string> => {
		if (visited.has(nodeId)) return new Set()
		visited.add(nodeId)
		const targets = new Set<string>()
		for (const edge of graph.edges.filter((candidate) => candidate.source === nodeId)) {
			if (removed.has(edge.target)) {
				for (const target of outsideTargets(edge.target, new Set(visited))) targets.add(target)
			} else {
				targets.add(edge.target)
			}
		}
		return targets
	}
	const healedTargets = new Map<string, string>()
	for (const incoming of boundaryIncoming) {
		const targets = [...outsideTargets(incoming.target)]
		// Deleting one branching step cannot safely guess which of several paths
		// should become the continuation. The UI offers an explicit section delete
		// for that case instead of leaving every child orphaned.
		if (targets.length > 1) return graph
		if (targets[0]) healedTargets.set(incoming.id, targets[0])
	}

	const edges = graph.edges.flatMap((edge) => {
		if (!removed.has(edge.source) && removed.has(edge.target)) {
			const target = healedTargets.get(edge.id)
			return target ? [{ ...edge, target }] : []
		}
		return removed.has(edge.source) || removed.has(edge.target) ? [] : [edge]
	})
	const outputKeys = new Set<string>()
	for (const edge of edges) {
		const key = `${edge.source}:${edge.source_handle}`
		if (outputKeys.has(key)) return graph
		outputKeys.add(key)
	}
  return {
    ...graph,
    nodes: graph.nodes.filter((node) => !removed.has(node.id)),
    edges,
  }
}

/** Convert editable legacy yes/no branches without changing their routing meaning.
 * Published versions remain immutable; only the working draft uses this helper.
 */
export function upgradeLegacyIfElseBranches(graph: WorkflowGraph): WorkflowGraph {
	const legacyIds = new Set(graph.nodes.filter((node) => node.type === 'condition.if_else' && node.type_version < 2).map((node) => node.id))
	if (!legacyIds.size) return graph
	return {
		...graph,
		nodes: graph.nodes.map((node) => legacyIds.has(node.id) ? {
			...node,
			type_version: 2,
			config: {
				branches: [{ handle: 'criteria-met', name: 'Criteria met', condition: structuredClone(node.config.condition || null) }],
			},
		} : node),
		edges: graph.edges.map((edge) => !legacyIds.has(edge.source) ? edge : {
			...edge,
			source_handle: edge.source_handle === 'true' ? 'criteria-met' : edge.source_handle === 'false' ? 'none' : edge.source_handle,
		}),
	}
}

export interface NodePlacement {
  position: Position
  edgeId?: string
  afterNodeId?: string
	sourceHandle?: string
}

export interface WorkflowClipboardPayload {
	mode: 'action' | 'following'
	rootId: string
	nodes: WorkflowNode[]
	edges: WorkflowEdge[]
	exits: Array<{ source: string; source_handle: string }>
}

export interface WorkflowPasteEligibility {
	allowed: boolean
	reason?: string
}

export function catalogNode(item: NodeCatalogItem, id: string, position: Position): WorkflowNode {
  return {
    id,
    type: item.type,
    type_version: item.type_version || 1,
    position,
    config: structuredClone(item.default_config || {}),
  }
}

export type AIChoicePath = { handle: string; label: string; description?: string }

export function aiChoicePaths(config: Record<string, unknown>): AIChoicePath[] {
	return Array.isArray(config.paths) ? config.paths.filter(
		(path): path is AIChoicePath => Boolean(path && typeof path.handle === 'string' && path.handle),
	) : []
}

export function hubOutputHandles(node: WorkflowNode) {
	const success = { handle: 'success', label: 'Success' }
	const failure = { handle: 'failure', label: 'Failed' }
	if (node.type === 'action.flow_agent') return [
		success, { handle: 'failed', label: 'Failed' }, { handle: 'denied', label: 'Denied' },
		{ handle: 'timed_out', label: 'Timed out' },
	]
	if (node.type === 'action.ai_function') return [
		success, { handle: 'low_confidence', label: 'Low confidence' }, failure,
	]
	if (node.type === 'action.ai_choice') return [
		...aiChoicePaths(node.config).map(({ handle, label }) => ({ handle, label: label || handle })),
		{ handle: 'uncertain', label: 'Uncertain' }, failure,
	]
	return undefined
}

export function canUseDefaultOutput(node?: WorkflowNode): boolean {
	return Boolean(node && !hubOutputHandles(node) && !node.type.startsWith('condition.') && !['action.ai_generate', 'action.ai_support_agent', 'action.human_approval'].includes(node.type) && (node.type !== 'delay.until_event' || (node.type_version >= 2 && !node.config.branch_on_timeout)) && !['end.complete', 'action.delete_record', 'action.go_to'].includes(node.type))
}

export function workflowNodeSourceHandles(node?: WorkflowNode): string[] {
	if (!node || ['end.complete', 'action.delete_record', 'action.go_to'].includes(node.type)) return []
	if (node.type === 'condition.if_else') {
		return node.type_version >= 2
			? [...(Array.isArray(node.config.branches) ? node.config.branches : []).flatMap((branch) => typeof branch === 'object' && branch ? [String((branch as Record<string, unknown>).handle || '')] : []), 'none'].filter(Boolean)
			: ['true', 'false']
	}
	if (node.type === 'condition.random_split') return (Array.isArray(node.config.branches) ? node.config.branches : []).flatMap((branch) => typeof branch === 'object' && branch ? [String((branch as Record<string, unknown>).handle || '')] : []).filter(Boolean)
	if (node.type === 'condition.deduplicate') return ['duplicate', 'unique']
	if (node.type === 'condition.switch') return [...(Array.isArray(node.config.cases) ? node.config.cases : []).flatMap((item) => typeof item === 'object' && item ? [String((item as Record<string, unknown>).handle || '')] : []), 'default'].filter(Boolean)
	if (node.type === 'delay.until_event' && (node.type_version < 2 || node.config.branch_on_timeout)) return ['event', 'timeout']
	if (node.type === 'action.ai_generate') return ['success', 'low_confidence', 'failure']
	if (node.type === 'action.ai_support_agent') return ['respond', 'handoff', 'failure']
	if (node.type === 'action.human_approval') return ['approved', 'rejected']
	const hubOutputs = hubOutputHandles(node)
	if (hubOutputs) return hubOutputs.map(({ handle }) => handle)
	return ['default']
}

/** Output that preserves the existing journey when a new branching step splits
 * an edge. The other outputs remain visibly unfinished and ready for authoring.
 */
export function workflowNodeContinuationHandle(node?: WorkflowNode): string | undefined {
	if (!node) return undefined
	if (canUseDefaultOutput(node)) return 'default'
	if (node.type === 'condition.if_else' || node.type === 'condition.switch') return node.type === 'condition.if_else' && node.type_version < 2 ? 'false' : node.type === 'condition.if_else' ? 'none' : 'default'
	if (node.type === 'condition.deduplicate') return 'unique'
	if (node.type === 'delay.until_event') return 'event'
	if (node.type === 'condition.random_split') return workflowNodeSourceHandles(node)[0]
	if (node.type === 'action.ai_generate') return 'success'
	if (node.type === 'action.ai_support_agent') return 'respond'
	if (node.type === 'action.human_approval') return 'approved'
	if (node.type === 'action.flow_agent' || node.type === 'action.ai_function') return 'success'
	if (node.type === 'action.ai_choice') return aiChoicePaths(node.config)[0]?.handle || 'uncertain'
	return undefined
}

export function upgradeHubDefaultEdges(graph: WorkflowGraph): WorkflowGraph {
	const nodesById = new Map(graph.nodes.map((node) => [node.id, node]))
	let changed = false
	const edges = graph.edges.map((edge) => {
		if (edge.source_handle !== 'default') return edge
		const node = nodesById.get(edge.source)
		if (!node || !hubOutputHandles(node)) return edge
		const handle = workflowNodeContinuationHandle(node)
		if (!handle || graph.edges.some((existing) =>
			existing.source === edge.source && existing.source_handle === handle
		)) return edge
		changed = true
		return { ...edge, source_handle: handle }
	})
	return changed ? { ...graph, edges } : graph
}

export function reachableWorkflowNodeIds(graph: WorkflowGraph): Set<string> {
	const reachable = new Set<string>()
	const pending = [graph.start_node_id]
	while (pending.length) {
		const nodeId = pending.shift()
		if (!nodeId || reachable.has(nodeId)) continue
		reachable.add(nodeId)
		for (const edge of graph.edges) if (edge.source === nodeId) pending.push(edge.target)
	}
	return reachable
}

function enrollmentTriggerCardCount(node: WorkflowNode) {
	if (node.type === 'trigger.any') return (Array.isArray(node.config.triggers) ? node.config.triggers : []).filter((entry) => entry && typeof entry === 'object').length
	if (node.type === 'trigger.event' && Array.isArray(node.config.events)) return node.config.events.filter((entry) => entry && typeof entry === 'object').length
	return 1
}

/** Keep React Flow rendering and automatic layout on the same node width. */
export function workflowNodeVisualWidth(node: WorkflowNode): number {
	if (['trigger.manual', 'trigger.document_insert', 'trigger.document_change', 'trigger.event', 'trigger.any'].includes(node.type)) {
		// Every enrollment trigger is a real canvas card and the final slot is the
		// Add trigger card. Do not cap this width: a cap creates an inner scrollbar
		// that cuts through the derived convergence line. React Flow already owns
		// canvas panning and zooming, so the enrollment boundary must expose its
		// complete structural width to layout and edge calculations.
		const items = enrollmentTriggerCardCount(node) + 1
		return Math.max(432, items * 216)
	}
	const outputs = workflowNodeSourceHandles(node)
	return outputs.length > 3 ? Math.min(1440, Math.max(252, outputs.length * 84)) : node.type.startsWith('trigger.') ? 310 : 252
}

/** Lay out the journey in rows. Reserve a lane for every branch output,
 * including an unfinished path, and keep shared downstream steps below all
 * of their incoming paths. A final width-aware pass prevents wide cards from
 * covering their neighbours on the same row.
 */
export function arrangeWorkflowGraph(graph: WorkflowGraph): WorkflowGraph {
	const nodeById = new Map(graph.nodes.map((node) => [node.id, node]))
	if (!nodeById.has(graph.start_node_id)) return graph
	const reachable = reachableWorkflowNodeIds(graph)
	const outgoing = new Map<string, typeof graph.edges>()
	const incomingCount = new Map<string, number>()
	for (const id of reachable) {
		outgoing.set(id, [])
		incomingCount.set(id, 0)
	}
	for (const edge of graph.edges) {
		if (!reachable.has(edge.source) || !reachable.has(edge.target)) continue
		outgoing.get(edge.source)?.push(edge)
		incomingCount.set(edge.target, (incomingCount.get(edge.target) || 0) + 1)
	}

	// Longest-path depth keeps a shared step below every parent in a diamond.
	// Cycles are tolerated: nodes left by the topological pass use their first
	// discovered depth, while the horizontal walk below guards its own recursion.
	const depths = new Map<string, number>([[graph.start_node_id, 0]])
	const queue = [...reachable].filter((id) => (incomingCount.get(id) || 0) === 0)
	for (let index = 0; index < queue.length; index++) {
		const id = queue[index]
		for (const edge of outgoing.get(id) || []) {
			depths.set(edge.target, Math.max(depths.get(edge.target) || 0, (depths.get(id) || 0) + 1))
			const remaining = (incomingCount.get(edge.target) || 0) - 1
			incomingCount.set(edge.target, remaining)
			if (remaining === 0) queue.push(edge.target)
		}
	}

	const centers = new Map<string, number>()
	const visiting = new Set<string>()
	let nextLane = 0
	const reserveLane = (width = 252) => {
		const laneWidth = Math.max(340, width + 88)
		const center = nextLane + laneWidth / 2
		nextLane += laneWidth
		return center
	}
	const place = (id: string, depth: number): number => {
		const existing = centers.get(id)
		if (existing !== undefined) return existing
		const node = nodeById.get(id)
		if (!node || visiting.has(id)) return reserveLane()
		if (!depths.has(id)) depths.set(id, depth)
		visiting.add(id)
		const handles = workflowNodeSourceHandles(node)
		const children = handles.map((handle) => {
			const edge = outgoing.get(id)?.find((candidate) => candidate.source_handle === handle)
			return edge && !visiting.has(edge.target) ? place(edge.target, depth + 1) : reserveLane()
		})
		visiting.delete(id)
		const center = children.length
			? (children[0] + children[children.length - 1]) / 2
			: reserveLane(workflowNodeVisualWidth(node))
		centers.set(id, center)
		return center
	}
	place(graph.start_node_id, 0)
	for (const id of reachable) if (!centers.has(id)) place(id, depths.get(id) || 0)

	const positions = new Map<string, Position>()
	const rows = new Map<number, string[]>()
	for (const id of reachable) {
		const depth = depths.get(id) || 0
		rows.set(depth, [...(rows.get(depth) || []), id])
	}
	for (const [depth, ids] of rows) {
		let right = Number.NEGATIVE_INFINITY
		for (const id of ids.sort((left, rightId) => (centers.get(left) || 0) - (centers.get(rightId) || 0))) {
			const node = nodeById.get(id) as WorkflowNode
			const width = workflowNodeVisualWidth(node)
			const preferredX = (centers.get(id) || 0) - width / 2
			const x = Math.max(preferredX, right + 88)
			positions.set(id, { x, y: 80 + depth * 280 })
			right = x + width
		}
	}
	const minimumX = Math.min(...[...positions.values()].map((position) => position.x), 80)
	const shiftX = minimumX < 80 ? 80 - minimumX : 0
	const maximumX = Math.max(...[...reachable].map((id) => (positions.get(id)?.x || 0) + workflowNodeVisualWidth(nodeById.get(id) as WorkflowNode) + shiftX), 332)
	graph.nodes.filter((node) => !reachable.has(node.id)).forEach((node, index) => {
		positions.set(node.id, { x: maximumX + 220, y: 80 + index * 220 })
	})

	let changed = false
	const nodes = graph.nodes.map((node) => {
		const position = positions.get(node.id)
		if (!position) return node
		const shifted = reachable.has(node.id) ? { x: position.x + shiftX, y: position.y } : position
		if (node.position.x === shifted.x && node.position.y === shifted.y) return node
		changed = true
		return { ...node, position: shifted }
	})
	return changed ? { ...graph, nodes } : graph
}

/** Pick a deterministic HubSpot-style insertion point so catalogue clicks never
 * create an unconnected step. Prefer the selected node, then the visually last
 * unfinished path. If every path is connected, insert into a selected or
 * visually last edge.
 */
export function suggestedNodePlacement(graph: WorkflowGraph, selectedNodeId?: string): NodePlacement | undefined {
	const nodeById = new Map(graph.nodes.map((node) => [node.id, node]))
	const candidates = [
		...(selectedNodeId ? graph.nodes.filter((node) => node.id === selectedNodeId) : []),
		...graph.nodes
			.filter((node) => node.id !== selectedNodeId)
			.sort((left, right) => (right.position?.y || 0) - (left.position?.y || 0) || (right.position?.x || 0) - (left.position?.x || 0)),
	]
	for (const node of candidates) {
		const handles = workflowNodeSourceHandles(node)
		const handle = handles.find((candidate) => !graph.edges.some((edge) => edge.source === node.id && edge.source_handle === candidate))
		if (!handle) continue
		const index = Math.max(handles.indexOf(handle), 0)
		const width = workflowNodeVisualWidth(node)
		return {
			position: {
				x: node.position.x + ((index + 0.5) / Math.max(handles.length, 1)) * width - 126,
				y: node.position.y + 210,
			},
			afterNodeId: node.id,
			sourceHandle: handle,
		}
	}
	const selected = selectedNodeId ? nodeById.get(selectedNodeId) : undefined
	const selectedHandles = workflowNodeSourceHandles(selected)
	const edge = selectedHandles.flatMap((handle) => graph.edges.filter((candidate) => candidate.source === selectedNodeId && candidate.source_handle === handle)).at(0)
		|| (selectedNodeId ? graph.edges.find((candidate) => candidate.target === selectedNodeId) : undefined)
		|| [...graph.edges].sort((left, right) => {
			const leftTarget = nodeById.get(left.target)?.position
			const rightTarget = nodeById.get(right.target)?.position
			return (rightTarget?.y || 0) - (leftTarget?.y || 0) || (rightTarget?.x || 0) - (leftTarget?.x || 0)
		})[0]
	if (!edge) return undefined
	const source = nodeById.get(edge.source)
	const target = nodeById.get(edge.target)
	return {
		position: target
			? { x: ((source?.position.x || target.position.x) + target.position.x) / 2, y: ((source?.position.y || target.position.y - 210) + target.position.y) / 2 }
			: { x: source?.position.x || 120, y: (source?.position.y || 120) + 210 },
		edgeId: edge.id,
	}
}

export function insertWorkflowNode(
  graph: WorkflowGraph,
  node: WorkflowNode,
  placement: NodePlacement,
  newEdgeId: string,
): WorkflowGraph {
  if (node.type.startsWith('trigger.') || graph.nodes.some((item) => item.id === node.id)) return graph
  const edges = [...graph.edges]
  const requestedEdge = placement.edgeId ? edges.find((edge) => edge.id === placement.edgeId) : undefined
  const after = placement.afterNodeId ? graph.nodes.find((item) => item.id === placement.afterNodeId) : undefined
	const afterHandle = placement.sourceHandle || (canUseDefaultOutput(after) ? 'default' : undefined)
	const defaultEdge = after && afterHandle
		? edges.find((edge) => edge.source === after.id && edge.source_handle === afterHandle)
    : undefined
  const insertionEdge = requestedEdge || defaultEdge

  if (insertionEdge) {
		const continuationHandle = workflowNodeContinuationHandle(node)
		if (!continuationHandle) return graph
    return {
      ...graph,
      nodes: [...graph.nodes, node],
      edges: [
        ...edges.map((edge) => edge.id === insertionEdge.id ? { ...edge, target: node.id } : edge),
		{ id: newEdgeId, source: node.id, source_handle: continuationHandle, target: insertionEdge.target },
      ],
    }
  }

	if (after && afterHandle && !edges.some((edge) => edge.source === after.id && edge.source_handle === afterHandle)) {
    return {
      ...graph,
      nodes: [...graph.nodes, node],
			edges: [...edges, { id: newEdgeId, source: after.id, source_handle: afterHandle, target: node.id }],
    }
  }
	return graph
}

export function duplicateWorkflowNode(
  graph: WorkflowGraph,
  source: WorkflowNode,
  id: string,
  placement: NodePlacement,
  newEdgeId: string,
): WorkflowGraph {
  if (source.type.startsWith('trigger.')) return graph
  const duplicate: WorkflowNode = {
    ...structuredClone(source),
    id,
    position: placement.position,
  }
  return insertWorkflowNode(graph, duplicate, placement, newEdgeId)
}

/** Return the connected downstream section owned exclusively by rootId.
 * A convergence point with an incoming edge from outside the section is a
 * boundary, so copying one branch never duplicates another branch or a shared
 * continuation.
 */
export function workflowSectionNodeIds(graph: WorkflowGraph, rootId: string): string[] {
  const root = graph.nodes.find((node) => node.id === rootId)
  if (!root || root.type.startsWith('trigger.')) return []
  const owned = new Set([rootId])
  let changed = true
  while (changed) {
    changed = false
    for (const edge of graph.edges) {
      if (!owned.has(edge.source) || owned.has(edge.target)) continue
      const incoming = graph.edges.filter((candidate) => candidate.target === edge.target)
      if (incoming.every((candidate) => owned.has(candidate.source))) {
        owned.add(edge.target)
        changed = true
      }
    }
  }
  return graph.nodes.filter((node) => owned.has(node.id)).map((node) => node.id)
}

export function duplicateWorkflowSection(
  graph: WorkflowGraph,
  rootId: string,
  placement: NodePlacement,
  nodeId: () => string,
  edgeId: () => string,
): { graph: WorkflowGraph; rootId?: string } {
  const sectionIds = new Set(workflowSectionNodeIds(graph, rootId))
  const root = graph.nodes.find((node) => node.id === rootId)
  if (!root || !sectionIds.size) return { graph }
  const ids = new Map([...sectionIds].map((id) => [id, nodeId()]))
  const offset = {
    x: placement.position.x - root.position.x,
    y: placement.position.y - root.position.y,
  }
  const clones = graph.nodes.filter((node) => sectionIds.has(node.id)).map((node) => ({
    ...structuredClone(node),
    id: ids.get(node.id)!,
    position: { x: node.position.x + offset.x, y: node.position.y + offset.y },
  }))
  const internalEdges = graph.edges.filter((edge) => sectionIds.has(edge.source) && sectionIds.has(edge.target)).map((edge) => ({
    ...structuredClone(edge),
    id: edgeId(),
    source: ids.get(edge.source)!,
    target: ids.get(edge.target)!,
  }))
  const requestedEdge = placement.edgeId ? graph.edges.find((edge) => edge.id === placement.edgeId) : undefined
  const after = placement.afterNodeId ? graph.nodes.find((node) => node.id === placement.afterNodeId) : undefined
  const afterHandle = placement.sourceHandle || (canUseDefaultOutput(after) ? 'default' : undefined)
  const insertionEdge = requestedEdge || (after && afterHandle ? graph.edges.find((edge) => edge.source === after.id && edge.source_handle === afterHandle) : undefined)
  let edges = [...graph.edges]
  const copiedRootId = ids.get(rootId)!
  if (insertionEdge) {
    edges = edges.map((edge) => edge.id === insertionEdge.id ? { ...edge, target: copiedRootId } : edge)
    const internalSources = new Set(internalEdges.map((edge) => edge.source))
    const originalBoundary = graph.edges.filter((edge) => sectionIds.has(edge.source) && !sectionIds.has(edge.target))
    const clonedBoundary = originalBoundary.map((edge) => ({ ...edge, id: edgeId(), source: ids.get(edge.source)!, target: insertionEdge.target }))
    if (!clonedBoundary.length) {
      for (const clone of clones) {
        if (!internalSources.has(clone.id) && canUseDefaultOutput(clone)) clonedBoundary.push({ id: edgeId(), source: clone.id, source_handle: 'default', target: insertionEdge.target })
      }
    }
    edges.push(...internalEdges, ...clonedBoundary)
  } else {
    edges.push(...internalEdges)
    if (after && afterHandle && !edges.some((edge) => edge.source === after.id && edge.source_handle === afterHandle)) {
      edges.push({ id: edgeId(), source: after.id, source_handle: afterHandle, target: copiedRootId })
    }
  }
  return { graph: { ...graph, nodes: [...graph.nodes, ...clones], edges }, rootId: copiedRootId }
}

function nestedOutputReferences(value: unknown, found = new Set<string>()): Set<string> {
	if (Array.isArray(value)) value.forEach((item) => nestedOutputReferences(item, found))
	else if (value && typeof value === 'object') {
		const row = value as Record<string, unknown>
		if (row.kind === 'node_output' && typeof row.node_id === 'string') found.add(row.node_id)
		Object.values(row).forEach((item) => nestedOutputReferences(item, found))
	}
	return found
}

function remapClipboardConfig(node: WorkflowNode, ids: Map<string, string>): Record<string, unknown> {
	const remap = (value: unknown): unknown => {
		if (Array.isArray(value)) return value.map(remap)
		if (!value || typeof value !== 'object') return value
		const row = Object.fromEntries(Object.entries(value as Record<string, unknown>).map(([key, item]) => [key, remap(item)]))
		if (row.kind === 'node_output' && typeof row.node_id === 'string' && ids.has(row.node_id)) row.node_id = ids.get(row.node_id)!
		return row
	}
	const config = remap(node.config) as Record<string, unknown>
	if (node.type === 'action.go_to' && typeof config.target_node_id === 'string' && ids.has(config.target_node_id)) config.target_node_id = ids.get(config.target_node_id)!
	return config
}

function graphDominators(graph: WorkflowGraph): Map<string, Set<string>> {
	const ids = graph.nodes.map((node) => node.id)
	const all = new Set(ids)
	const predecessors = new Map(ids.map((id) => [id, [] as string[]]))
	graph.edges.forEach((edge) => predecessors.get(edge.target)?.push(edge.source))
	graph.nodes.filter((node) => node.type === 'action.go_to').forEach((node) => {
		const target = String(node.config.target_node_id || '')
		if (all.has(target)) predecessors.get(target)?.push(node.id)
	})
	const result = new Map(ids.map((id) => [id, id === graph.start_node_id ? new Set([id]) : new Set(all)]))
	let changed = true
	while (changed) {
		changed = false
		for (const id of ids) {
			if (id === graph.start_node_id) continue
			const parents = predecessors.get(id) || []
			const next = parents.length
				? parents.map((parent) => result.get(parent) || new Set<string>()).reduce((left, right) => new Set([...left].filter((item) => right.has(item))), new Set(all))
				: new Set<string>()
			next.add(id)
			const previous = result.get(id)!
			if (previous.size !== next.size || [...previous].some((item) => !next.has(item))) {
				result.set(id, next)
				changed = true
			}
		}
	}
	return result
}

function graphCanReach(graph: WorkflowGraph, sourceId: string, targetId: string): boolean {
	const visited = new Set<string>()
	const pending = [sourceId]
	while (pending.length) {
		const current = pending.pop()
		if (!current || visited.has(current)) continue
		if (current === targetId) return true
		visited.add(current)
		graph.edges.filter((edge) => edge.source === current).forEach((edge) => pending.push(edge.target))
		const node = graph.nodes.find((candidate) => candidate.id === current)
		const goToTarget = node?.type === 'action.go_to' ? String(node.config.target_node_id || '') : ''
		if (goToTarget) pending.push(goToTarget)
	}
	return false
}

export function createWorkflowClipboard(graph: WorkflowGraph, rootId: string, mode: WorkflowClipboardPayload['mode']): WorkflowClipboardPayload | undefined {
	const root = graph.nodes.find((node) => node.id === rootId)
	if (!root || root.type.startsWith('trigger.')) return undefined
	const ids = new Set(mode === 'following' ? workflowSectionNodeIds(graph, rootId) : [rootId])
	return {
		mode,
		rootId,
		nodes: structuredClone(graph.nodes.filter((node) => ids.has(node.id))),
		edges: structuredClone(graph.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target))),
		exits: structuredClone(graph.edges.filter((edge) => ids.has(edge.source) && !ids.has(edge.target)).map(({ source, source_handle }) => ({ source, source_handle }))),
	}
}

export function workflowPasteEligibility(graph: WorkflowGraph, payload: WorkflowClipboardPayload, placement: Pick<NodePlacement, 'edgeId' | 'afterNodeId'>): WorkflowPasteEligibility {
	const insertionEdge = placement.edgeId ? graph.edges.find((edge) => edge.id === placement.edgeId) : undefined
	const anchorId = insertionEdge?.source || placement.afterNodeId
	if (!anchorId || !graph.nodes.some((node) => node.id === anchorId)) return { allowed: false, reason: 'This paste location no longer exists.' }
	const hasBranch = payload.nodes.some((node) => workflowNodeSourceHandles(node).length > 1)
	if (insertionEdge && hasBranch) return { allowed: false, reason: 'Copied branches can only be pasted at the end of a path.' }
	const internalSources = new Set(payload.edges.map((edge) => edge.source))
	const canContinue = payload.exits.length || payload.nodes.some((node) => !internalSources.has(node.id) && workflowNodeContinuationHandle(node))
	if (insertionEdge && !canContinue) return { allowed: false, reason: 'This copied section ends the path and can only be pasted at an END point.' }
	const internalIds = new Set(payload.nodes.map((node) => node.id))
	const graphIds = new Set(graph.nodes.map((node) => node.id))
	const anchorDominators = graphDominators(graph).get(anchorId) || new Set<string>()
	const externalOutputs = new Set(payload.nodes.flatMap((node) => [...nestedOutputReferences(node.config)]).filter((id) => !internalIds.has(id)))
	for (const reference of externalOutputs) {
		if (!graphIds.has(reference)) return { allowed: false, reason: 'A referenced earlier action no longer exists.' }
		if (!anchorDominators.has(reference)) return { allowed: false, reason: 'An earlier-action output would not be available on this path.' }
	}
	for (const node of payload.nodes) {
		if (node.type !== 'action.go_to') continue
		const target = String(node.config.target_node_id || '')
		if (target && !internalIds.has(target) && (!graphIds.has(target) || target === graph.start_node_id)) return { allowed: false, reason: 'A Go To destination no longer exists.' }
		if (target && !internalIds.has(target) && graphCanReach(graph, target, anchorId)) {
			return { allowed: false, reason: 'This Go To destination would create a workflow loop.' }
		}
	}
	return { allowed: true }
}

export function pasteWorkflowClipboard(graph: WorkflowGraph, payload: WorkflowClipboardPayload, placement: NodePlacement, nodeId: () => string, edgeId: () => string): { graph: WorkflowGraph; rootId?: string; reason?: string } {
	const eligibility = workflowPasteEligibility(graph, payload, placement)
	if (!eligibility.allowed) return { graph, reason: eligibility.reason }
	const root = payload.nodes.find((node) => node.id === payload.rootId)
	if (!root) return { graph, reason: 'The copied action is unavailable.' }
	const ids = new Map(payload.nodes.map((node) => [node.id, nodeId()]))
	const offset = { x: placement.position.x - root.position.x, y: placement.position.y - root.position.y }
	const clones = payload.nodes.map((node) => ({
		...structuredClone(node),
		id: ids.get(node.id)!,
		position: { x: node.position.x + offset.x, y: node.position.y + offset.y },
		config: remapClipboardConfig(node, ids),
	}))
	const internalEdges = payload.edges.map((edge) => ({ ...structuredClone(edge), id: edgeId(), source: ids.get(edge.source)!, target: ids.get(edge.target)! }))
	const requestedEdge = placement.edgeId ? graph.edges.find((edge) => edge.id === placement.edgeId) : undefined
	const after = placement.afterNodeId ? graph.nodes.find((node) => node.id === placement.afterNodeId) : undefined
	const afterHandle = placement.sourceHandle || (canUseDefaultOutput(after) ? 'default' : undefined)
	const insertionEdge = requestedEdge || (after && afterHandle ? graph.edges.find((edge) => edge.source === after.id && edge.source_handle === afterHandle) : undefined)
	const copiedRootId = ids.get(payload.rootId)!
	let edges = [...graph.edges]
	if (insertionEdge) {
		edges = edges.map((edge) => edge.id === insertionEdge.id ? { ...edge, target: copiedRootId } : edge)
		const boundaries = payload.exits.length
			? payload.exits.map((exit) => ({ id: edgeId(), source: ids.get(exit.source)!, source_handle: exit.source_handle, target: insertionEdge.target }))
			: clones.flatMap((clone) => {
				const handle = internalEdges.some((edge) => edge.source === clone.id) ? undefined : workflowNodeContinuationHandle(clone)
				return handle ? [{ id: edgeId(), source: clone.id, source_handle: handle, target: insertionEdge.target }] : []
			})
		edges.push(...internalEdges, ...boundaries)
	} else {
		edges.push(...internalEdges)
		if (!after || !afterHandle || edges.some((edge) => edge.source === after.id && edge.source_handle === afterHandle)) return { graph, reason: 'This paste location is already connected.' }
		edges.push({ id: edgeId(), source: after.id, source_handle: afterHandle, target: copiedRootId })
	}
	return { graph: { ...graph, nodes: [...graph.nodes, ...clones], edges }, rootId: copiedRootId }
}


export function relocateWorkflowNodeToPlacement(
  graph: WorkflowGraph,
  nodeId: string,
  placement: NodePlacement,
  newEdgeId: string,
): WorkflowGraph {
  const node = graph.nodes.find((item) => item.id === nodeId)
  if (!node || node.type.startsWith('trigger.') || !canUseDefaultOutput(node)) return graph
  const downstream = new Set<string>()
  const pending = graph.edges.filter((edge) => edge.source === nodeId).map((edge) => edge.target)
  while (pending.length) {
    const current = pending.shift()
    if (!current || downstream.has(current)) continue
    downstream.add(current)
    for (const edge of graph.edges) if (edge.source === current) pending.push(edge.target)
  }
  const requestedTargetEdge = placement.edgeId ? graph.edges.find((edge) => edge.id === placement.edgeId) : undefined
  if (requestedTargetEdge && (downstream.has(requestedTargetEdge.source) || downstream.has(requestedTargetEdge.target))) return graph
  if (placement.afterNodeId && downstream.has(placement.afterNodeId)) return graph

  const incoming = graph.edges.filter((edge) => edge.target === nodeId)
  const outgoing = graph.edges.filter((edge) => edge.source === nodeId)
  if (incoming.length > 1 || outgoing.length > 1) return {
    ...graph,
    nodes: graph.nodes.map((item) => item.id === nodeId ? { ...item, position: placement.position } : item),
  }

  let edges = graph.edges.filter((edge) => edge.source !== nodeId && edge.target !== nodeId)
  if (incoming[0] && outgoing[0]) {
    edges.push({ ...incoming[0], target: outgoing[0].target })
  }

  const requestedEdge = placement.edgeId ? edges.find((edge) => edge.id === placement.edgeId) : undefined
  const after = placement.afterNodeId ? graph.nodes.find((item) => item.id === placement.afterNodeId) : undefined
  const afterHandle = placement.sourceHandle || (canUseDefaultOutput(after) ? 'default' : undefined)
  const defaultEdge = after && afterHandle
    ? edges.find((edge) => edge.source === after.id && edge.source_handle === afterHandle)
    : undefined
  const insertionEdge = requestedEdge || defaultEdge

  if (insertionEdge) {
    edges = [
      ...edges.map((edge) => edge.id === insertionEdge.id ? { ...edge, target: nodeId } : edge),
      { id: newEdgeId, source: nodeId, source_handle: 'default', target: insertionEdge.target },
    ]
  } else if (after && afterHandle && !edges.some((edge) => edge.source === after.id && edge.source_handle === afterHandle)) {
    edges = [...edges, { id: newEdgeId, source: after.id, source_handle: afterHandle, target: nodeId }]
  } else {
    return {
      ...graph,
      nodes: graph.nodes.map((item) => item.id === nodeId ? { ...item, position: placement.position } : item),
    }
  }

  return {
    ...graph,
    nodes: graph.nodes.map((item) => item.id === nodeId ? { ...item, position: placement.position } : item),
    edges,
  }
}

export function relocateWorkflowNode(
  graph: WorkflowGraph,
  nodeId: string,
  targetEdgeId: string,
  position: Position,
  newEdgeId: string,
): WorkflowGraph {
  const node = graph.nodes.find((item) => item.id === nodeId)
  const targetEdge = graph.edges.find((edge) => edge.id === targetEdgeId)
  const incoming = graph.edges.filter((edge) => edge.target === nodeId)
  const outgoing = graph.edges.filter((edge) => edge.source === nodeId)
  if (
    !node
    || !targetEdge
    || node.type.startsWith('trigger.')
    || !canUseDefaultOutput(node)
    || incoming.length > 1
    || outgoing.length > 1
    || targetEdge.source === nodeId
    || targetEdge.target === nodeId
  ) return { ...graph, nodes: graph.nodes.map((item) => item.id === nodeId ? { ...item, position } : item) }

  let edges = graph.edges.filter((edge) => edge.source !== nodeId && edge.target !== nodeId)
  if (incoming[0] && outgoing[0]) {
    edges.push({ ...incoming[0], target: outgoing[0].target })
  }
  const insertionEdge = edges.find((edge) => edge.id === targetEdgeId)
  if (!insertionEdge) return graph
  edges = [
    ...edges.map((edge) => edge.id === insertionEdge.id ? { ...edge, target: nodeId } : edge),
    { id: newEdgeId, source: nodeId, source_handle: 'default', target: insertionEdge.target },
  ]
  return {
    ...graph,
    nodes: graph.nodes.map((item) => item.id === nodeId ? { ...item, position } : item),
    edges,
  }
}
