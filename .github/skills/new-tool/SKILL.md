---
name: new-tool
description: Add a scoped read or proposal tool
disable-model-invocation: true
---
Implement the requested tool as a read or proposal operation only. Inject
verified identity from server-side context, validate its input and output, add
scope tests, and ensure the tool cannot execute an irreversible action.
