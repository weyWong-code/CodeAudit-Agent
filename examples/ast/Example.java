package demo;

import java.util.List;
import static java.util.Objects.requireNonNull;

@interface Audit {
    String value() default "demo";
}

interface Named extends Runnable {
    String name();
}

class Base {}

@Audit("订单")
public class OrderService extends Base implements Named {
    public OrderService(String name) {
        requireNonNull(name);
    }

    @Override
    public void run() {
        process("订单", 1, 2);
    }

    @Audit("检查")
    public String process(@Audit("参数") final String text, int... counts) {
        if (text == null) {
            throw new IllegalArgumentException();
        }
        try {
            return send(text);
        } catch (RuntimeException error) {
            return "失败";
        }
    }

    public String name() { return "订单"; }
    private String send(String text) { return text; }

    class Nested {
        void process() {}
    }
}

record Result(String value, int count) {
    Result { requireNonNull(value); }
}

enum Status { READY, DONE }
