<script setup>
import { computed } from "vue";
import { answerBlocks } from "../assistant-text.js";
const props = defineProps({ text: { type: String, default: "" } });
const blocks = computed(() => answerBlocks(props.text));
</script>

<template>
  <div class="answer-copy" data-testid="answer-content">
    <template v-for="(block, index) in blocks" :key="index">
      <component :is="block.tag" v-if="block.items" :start="block.tag === 'ol' ? block.start : undefined">
        <li v-for="(item, i) in block.items" :key="i">
          <component :is="part.tag" v-for="(part, k) in item.parts" :key="k">{{ part.text }}</component>
          <ul v-if="item.children.length">
            <li v-for="(row, j) in item.children" :key="j">
              <component :is="part.tag" v-for="(part, k) in row" :key="k">{{ part.text }}</component>
            </li>
          </ul>
        </li>
      </component>
      <component :is="block.tag" v-else>
        <component :is="part.tag" v-for="(part, k) in block.parts" :key="k">{{ part.text }}</component>
      </component>
    </template>
  </div>
</template>

<style scoped>
.answer-copy { font-size: 16px; line-height: 1.9; overflow-wrap: anywhere; }
.answer-copy p { margin: .45em 0; }
.answer-copy h3 { font: 600 1.2em/1.6 var(--serif, serif); margin: 1em 0 .25em; }
.answer-copy ol, .answer-copy ul { padding-inline-start: 1.45em; margin: .55em 0; }
.answer-copy ol > li + li { margin-top: .85em; }
.answer-copy li > ul { margin: .2em 0; }
.answer-copy strong { font-weight: 650; }
.answer-copy code { border-radius: 4px; padding: .1em .3em; background: #eee9df; font-size: .9em; }
</style>
