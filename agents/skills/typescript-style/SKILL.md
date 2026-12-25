---
name: typescript-style
description: >-
  Modern TypeScript and React engineering guide covering strict tsconfig.json
  settings, Biome v2 cognitive complexity and React hook rules, ESLint
  strictTypeChecked alternatives, and pnpm verification workflows. Activate when
  writing, reviewing, or configuring TypeScript or React applications.
---

# Modern TypeScript & React Engineering Guide

Follow these standards for all TypeScript and React GUI applications, using `pnpm` by default unless an existing lockfile dictates `npm` or `yarn`.

## 1. Strict TypeScript (`tsconfig.json` Baseline)
Enable full strictness beyond `"strict": true` so array indexing, optional props, and missing returns are caught at compile time:

```json
{
  "compilerOptions": {
    "strict": true,
    "noUncheckedIndexedAccess": true,
    "exactOptionalPropertyTypes": true,
    "noImplicitReturns": true,
    "noFallthroughCasesInSwitch": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "verbatimModuleSyntax": true,
    "isolatedModules": true,
    "moduleResolution": "bundler",
    "jsx": "react-jsx",
    "noEmit": true
  }
}
```

- **Library Compatibility Note**: Relax `exactOptionalPropertyTypes` if wrapping third-party UI libraries (Radix, MUI, TanStack) that declare `prop?: T` without `| undefined`.

- **No `any` Leakage**: Ban `any`. Use `unknown` with type narrowing or runtime schema validation (`zod`, `valibot`) at API, JSON, and storage boundaries.
- **Data Modeling**: Prefer discriminated unions (`{ status: "loading" } | { status: "ready"; data: T }`) over boolean flag bags (`isLoading`, `isError`, `data?`).
- **Explicit Boundaries**: Use `import type` for type-only imports (`verbatimModuleSyntax`), and explicitly type exported functions, API contracts, and custom hook return values.

## 2. React Component & Hook Hygiene
- **Separation of Concerns**: Keep components focused on rendering; extract stateful or effectful logic into custom hooks (`use*`) and pure transformations into plain `.ts` modules.
- **No Derived State in `useEffect`**: Compute derived values directly during render instead of syncing state inside `useEffect`. Add `useMemo` only when profiling justifies it.
- **Flat JSX Control Flow**: Replace nested ternaries in JSX with early returns, lookup maps (`Record<Status, ReactNode>`), or small focused sub-components.
- **Hook Rules**: Never suppress `useExhaustiveDependencies` / `react-hooks/exhaustive-deps`; fix the missing dependency or restructure the effect.

## 3. Complexity & Linter Baselines
Biome and ESLint resolve per-repo (there is no global `~/.config` fallback). Include one of these configurations in every TypeScript/React project.

### Default: Biome v2 (`biome.json`)
Use Biome for greenfield and modern apps (single fast binary for linting, formatting, and import sorting):

```json
{
  "$schema": "./node_modules/@biomejs/biome/configuration_schema.json",
  "vcs": {
    "enabled": true,
    "clientKind": "git",
    "useIgnoreFile": true
  },
  "formatter": {
    "enabled": true,
    "indentStyle": "space",
    "indentWidth": 2
  },
  "linter": {
    "enabled": true,
    "rules": {
      "recommended": true,
      "complexity": {
        "noExcessiveCognitiveComplexity": {
          "level": "error",
          "options": { "maxComplexity": 15 }
        }
      },
      "style": {
        "noNestedTernary": "error"
      },
      "suspicious": {
        "noExplicitAny": "error"
      },
      "correctness": {
        "useHookAtTopLevel": "error",
        "useExhaustiveDependencies": "error"
      }
    }
  },
  "assist": {
    "enabled": true,
    "actions": {
      "source": {
        "organizeImports": "on"
      }
    }
  }
}
```

### Alternative: ESLint Flat Config (`eslint.config.mjs`)
For existing ESLint repos or when deep type-aware linting is required, use `typescript-eslint` (`strictTypeChecked`) with `eslint-plugin-react-hooks` and core complexity rules:

- **Rules**: `...tseslint.configs.strictTypeChecked`, `...reactHooks.configs.recommended.rules`, `"complexity": ["error", 10]`, `"max-depth": ["error", 4]`, `"max-params": ["error", 5]`.
- **Type-Aware Wins**: Catches `@typescript-eslint/no-floating-promises`, `no-misused-promises` (e.g., async handlers passed directly to JSX `onClick`), `switch-exhaustiveness-check`, and `no-unnecessary-condition`.
- **Avoid `max-lines-per-function` on `.tsx`**: Clean declarative JSX components routinely span 60–80 lines with low complexity; enforce cognitive/cyclomatic complexity and nesting depth instead of artificial JSX line caps.

### Refactoring Complexity
When complexity limits trigger, extract custom hooks or pure helpers, invert conditions into guard clauses / early returns, or replace branch chains with dispatch maps. Never silence checks with `// biome-ignore` or `// eslint-disable`.

## 4. Tooling & Verification Workflow (`pnpm`)
Verify every TypeScript/React change before declaring done:

1. **Type Check**:
   ```sh
   pnpm exec tsc --noEmit
   ```
2. **Lint, Format & Organize Imports**:
   ```sh
   pnpm exec biome check --write .  # or `pnpm lint` for ESLint repos
   ```
3. **Tests & Build**:
   ```sh
   pnpm test
   pnpm build
   ```
   - Prefer `fast-check` property-based tests for parsers, state machines, and math/format invariants.

## 5. Sandbox & Command Shaping Notes
- Commands that install dependencies (`npm`/`pnpm install`), bind local ports (`next dev`/`start`, `vite`), fetch remote assets during builds (e.g., `next/font/google`), or launch headless browsers/PDF exporters (Chrome, Playwright) fail in Antigravity's default sandbox — pass `BypassSandbox: true` on the first attempt.
- Avoid leading inline environment assignments (`VAR=val npm run ...`) when running `npm`/`pnpm` scripts; they disable single-binary prefix auto-approval (`command(npm run)` / `command(pnpm run)`). Prefer CLI flags, script arguments, or `.env` configuration when available.
