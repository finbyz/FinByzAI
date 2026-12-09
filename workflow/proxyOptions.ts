import type { IncomingMessage } from 'node:http'

// The dev proxy needs the bench's port. A build outside a bench (a worktree, CI) has no such file.
let webserver_port = 8000;
try {
	webserver_port = require('../../../sites/common_site_config.json').webserver_port ?? webserver_port;
} catch {
	/* not inside a bench */
}

export default {
	'^/(app|api|assets|files|private)': {
		target: `http://127.0.0.1:${webserver_port}`,
		ws: true,
		router: function(req: IncomingMessage) {
			const site_name = (req.headers.host || 'localhost').split(':')[0];
			return `http://${site_name}:${webserver_port}`;
		}
	}
};
