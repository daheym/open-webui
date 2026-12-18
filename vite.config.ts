import { sveltekit } from '@sveltejs/kit/vite';
import { defaultClientConditions, defineConfig } from 'vite';
import { resolveBuildInfo } from './scripts/build-info.js';
import { resolveThirdPartyNotices } from './scripts/third-party-notices.js';

import { viteStaticCopy } from 'vite-plugin-static-copy';

const backendTarget = process.env.WEBUI_BACKEND_URL || 'http://localhost:8080';
// The isolated Docker proxy must preserve the browser's host for same-origin session checks.
const changeOrigin = !process.env.WEBUI_BACKEND_URL;
const buildInfo = resolveBuildInfo();

const { notices, licensesText } = await resolveThirdPartyNotices();

export default defineConfig({
	resolve: {
		conditions: [...defaultClientConditions, 'onnxruntime-web-use-extern-wasm']
	},
	plugins: [
		sveltekit(),
		{
			name: 'third-party-licenses',
			apply: 'build',
			generateBundle() {
				this.emitFile({
					type: 'asset',
					fileName: 'THIRD_PARTY_LICENSES.txt',
					source: licensesText
				});
			}
		},
		viteStaticCopy({
			targets: [
				{ src: 'node_modules/chart.js/dist/chart.umd.min.js', dest: 'visualizations' },
				{ src: 'node_modules/dompurify/dist/purify.min.js', dest: 'visualizations' },
				{ src: 'node_modules/chart.js/LICENSE.md', dest: 'licenses/visualizations/chartjs' },
				{ src: 'node_modules/dompurify/LICENSE', dest: 'licenses/visualizations/dompurify' },
				{
					src: 'src/lib/encryption/vendor/THIRD_PARTY_LICENSES.txt',
					dest: 'licenses/encryption'
				},
				{
					src: ['node_modules/@novnc/novnc/docs/LICENSE*', 'node_modules/@novnc/novnc/AUTHORS'],
					dest: 'licenses/novnc'
				},
				{
					src: 'node_modules/onnxruntime-web/dist/*.jsep.*',

					dest: 'wasm'
				},
				{
					src: 'node_modules/pdfjs-dist/wasm/*',
					dest: 'wasm'
				}
			]
		})
	],
	define: {
		APP_VERSION: JSON.stringify(process.env.npm_package_version),
		APP_BUILD_HASH: JSON.stringify(buildInfo.hash),
		APP_BUILD_CHANNEL: JSON.stringify(buildInfo.channel),
		APP_LICENSES: JSON.stringify(notices)
	},
	build: {
		target: 'es2022',
		sourcemap: true
	},
	optimizeDeps: {
		esbuildOptions: { target: 'es2022' }
	},
	server: {
		proxy: {
			'/api': {
				target: backendTarget,
				changeOrigin,
				ws: true
			},
			'/ollama': {
				target: backendTarget,
				changeOrigin
			},
			'/openai': {
				target: backendTarget,
				changeOrigin
			},
			'/oauth': {
				target: backendTarget,
				changeOrigin
			},
			'/ws': {
				target: backendTarget,
				changeOrigin,
				ws: true
			}
		}
	},
	worker: {
		format: 'es'
	},
	esbuild: {
		pure: process.env.ENV === 'dev' ? [] : ['console.log', 'console.debug', 'console.error']
	}
});
