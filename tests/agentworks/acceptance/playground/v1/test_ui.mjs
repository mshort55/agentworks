import assert from "node:assert/strict"
import {render} from "./ui.mjs"
assert.equal(render([{title:"Read", completed:true}, {title:"Write"}]), "Read\nWrite")
