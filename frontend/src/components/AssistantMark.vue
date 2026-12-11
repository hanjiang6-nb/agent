<template>
  <span class="assistant-mark" aria-hidden="true"><i></i></span>
</template>

<style scoped>
.assistant-mark {
  display: inline-block;
  width: 1em;
  height: 1em;
  flex: none;
  vertical-align: -.13em;
  position: relative;
  isolation: isolate;
}
.assistant-mark::before, .assistant-mark::after {
  content: "";
  position: absolute;
}
.assistant-mark::before {
  inset: .09em .05em .05em .06em;
  border-radius: 51% 49% 46% 48% / 57% 54% 44% 43%;
  transform: rotate(-13deg);
  background: radial-gradient(ellipse at 29% 24%, #f5b07f 0%, #eb9063 33%, #ce6946 69%, #b45234 100%);
  box-shadow: inset -.035em -.055em .08em #9c472636;
}
.assistant-mark::after {
  left: .26em;
  top: .08em;
  width: .20em;
  height: .095em;
  border-radius: 90% 50% 10% 65%;
  background: #925135;
  transform: rotate(22deg);
}
.assistant-mark i {
  position: absolute;
  z-index: 1;
  top: .48em;
  left: .47em;
  width: .073em;
  height: .104em;
  border-radius: 50%;
  transform: rotate(-8deg);
  background: #583523;
  box-shadow: .22em 0 #583523;
}
</style>
